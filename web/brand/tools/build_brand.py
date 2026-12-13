"""Build Actualic's web brand assets from the supplied logo files.

The supplied files are flat images: the gradient wordmark on black, the
wordmark for light backgrounds on white, and the star-and-"a" mark on black.
This script removes those backgrounds without redrawing anything, splits each
wordmark into its star-and-"a" icon and seven letter shapes for the animated
logo, renders favicons, app icons and the link preview, and regenerates
logo.css from the animation timings below.

Run from the repository root:

    py -3.14 web/brand/tools/build_brand.py

Requires Pillow and NumPy. Replace the files in web/brand/source (keeping
their names) and run it again when higher-resolution artwork is available.
"""

import json
from collections import deque
from pathlib import Path

from PIL import Image, ImageDraw

BRAND = Path(__file__).resolve().parents[1]
SOURCE = BRAND / "source"
ASSETS = BRAND / "assets"

# theme -> (supplied file, the flat background it was supplied on)
WORDMARKS = {
    "dark": ("actualic-wordmark-on-dark.png", "black"),
    "light": ("actualic-wordmark-on-light.png", "white"),
}
MARK = "actualic-mark-on-dark.png"
LETTERS = 7  # "ctualic" after the star-and-"a" icon

# Logo animation timings in milliseconds. tokens.css documents the same values.
ENTER, REVEAL, HOLD, RETRACT, REST = 400, 900, 1800, 900, 600
LETTER = 300  # each letter's slide inside the reveal and retract windows
CYCLE = REVEAL + HOLD + RETRACT + REST

TILE = (9, 8, 12, 255)  # --ac-black, behind app icons
GLOW = (126, 37, 235)  # electric purple from the wordmark


# Background removal -------------------------------------------------------


def _max_filter(values, radius):
    import numpy as np

    height, width = values.shape
    padded = np.pad(values, radius)
    result = np.zeros_like(values)
    for dy in range(2 * radius + 1):
        for dx in range(2 * radius + 1):
            np.maximum(result, padded[dy : dy + height, dx : dx + width], out=result)
    return result


def _components(mask):
    """Label 8-connected regions. Returns labels and (area, x0, x1, y0, y1) per label."""
    import numpy as np

    height, width = mask.shape
    labels = np.zeros(mask.shape, np.int32)
    boxes = [None]
    for y, x in zip(*np.nonzero(mask)):
        if labels[y, x]:
            continue
        label = len(boxes)
        labels[y, x] = label
        queue = deque([(y, x)])
        area, x0, x1, y0, y1 = 0, x, x, y, y
        while queue:
            cy, cx = queue.popleft()
            area += 1
            x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
            for ny in (cy - 1, cy, cy + 1):
                for nx in (cx - 1, cx, cx + 1):
                    if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not labels[ny, nx]:
                        labels[ny, nx] = label
                        queue.append((ny, nx))
        boxes.append((area, int(x0), int(x1), int(y0), int(y1)))
    return labels, boxes


def _grow(seeds, region, limit=None):
    """Spread seed labels (>0) through region pixels, nearest seed first, at most limit steps."""
    import numpy as np

    height, width = seeds.shape
    owner = seeds.copy()
    queue = deque((y, x, 0) for y, x in zip(*np.nonzero(owner)))
    while queue:
        y, x, steps = queue.popleft()
        if limit is not None and steps >= limit:
            continue
        for ny in (y - 1, y, y + 1):
            for nx in (x - 1, x, x + 1):
                if 0 <= ny < height and 0 <= nx < width and region[ny, nx] and not owner[ny, nx]:
                    owner[ny, nx] = owner[y, x]
                    queue.append((ny, nx, steps + 1))
    return owner


def remove_background(path, background):
    """Return RGBA pixels with the flat background removed.

    Alpha follows each pixel's distance from the background relative to the
    strongest logo pixel nearby, so interiors keep their exact colours at full
    opacity and anti-aliased edges stay soft. Compression ringing beside strong
    edges and isolated specks, which are not part of the logo, are dropped.
    """
    import numpy as np

    rgb = np.asarray(Image.open(path).convert("RGB")).astype(np.float64)
    ink = rgb.max(2) if background == "black" else 255 - rgb.min(2)
    peak = _max_filter(ink, 4)
    low = np.maximum(3.0, 0.08 * peak)
    level, reference = ink, peak
    if background == "white":
        # The light wordmark fades to near-white at the star and first "a", where
        # compression blocks are as strong as the ink. Estimate alpha there from
        # lightly smoothed ink against the immediate neighbourhood so those pale
        # shapes stay evenly opaque.
        padded = np.pad(ink, 1, mode="edge")
        height, width = ink.shape
        smooth = sum(padded[dy : dy + height, dx : dx + width] for dy in range(3) for dx in range(3)) / 9
        pale = peak < 100
        level = np.where(pale, smooth, ink)
        reference = np.where(pale, _max_filter(smooth, 1), peak)
    span = 0.85 * reference - low
    alpha = np.where(span > 2, np.clip((level - low) / np.where(span > 2, span, 1), 0, 1), 0)

    labels, boxes = _components(alpha > 0.25)
    keep = np.zeros(len(boxes), bool)
    for label in range(1, len(boxes)):
        strongest = ink[labels == label].max()
        # Logo shapes are large or strongly inked; ringing is small or barely inked.
        keep[label] = strongest >= 40 or (boxes[label][0] >= 40 and strongest >= 12)
    seeds = np.where(keep[labels], 1, 0).astype(np.int32)
    # Anti-aliased edges are at most two pixels wide; anything further out is ringing.
    alpha = np.where(_grow(seeds, alpha > 0, limit=2) > 0, alpha, 0)

    safe = np.where(alpha > 0, alpha, 1)[..., None]
    colour = rgb / safe if background == "black" else 255 - (255 - rgb) / safe
    opacity = np.rint(alpha * 255)
    colour = np.where(opacity[..., None] > 0, np.clip(np.rint(colour), 0, 255), 0)
    return np.dstack([colour, opacity]).astype(np.uint8)


def split_layers(rgba):
    """Split a wordmark into [icon, letter 1 ... letter 7] RGBA layers.

    Every visible pixel belongs to exactly one layer, so stacking the layers
    reproduces the wordmark exactly.
    """
    import numpy as np

    alpha = rgba[..., 3]
    labels, boxes = _components(alpha >= 128)
    shapes = sorted(
        (boxes[label][1], label) for label in range(1, len(boxes)) if boxes[label][0] >= 150
    )
    groups, spans = [], []
    for x0, label in shapes:
        x1 = boxes[label][2]
        # Only letters merge (the dot and stem of "i"); the icon stands alone.
        if len(groups) > 1 and min(x1, spans[-1][1]) - max(x0, spans[-1][0]) > 0.5 * (x1 - x0):
            groups[-1].append(label)
            spans[-1] = (min(spans[-1][0], x0), max(spans[-1][1], x1))
        else:
            groups.append([label])
            spans.append((x0, x1))
    if len(groups) != 1 + LETTERS:
        raise ValueError(f"Expected the icon and {LETTERS} letters, found {len(groups)} shapes.")

    seeds = np.zeros(alpha.shape, np.int32)
    for index, group in enumerate(groups, 1):
        for label in group:
            seeds[labels == label] = index
    owner = _grow(seeds, alpha > 0)
    stray = np.argwhere((alpha > 0) & (owner == 0))
    if len(stray):
        owned = np.argwhere(owner > 0)
        for y, x in stray:
            nearest = owned[((owned - (y, x)) ** 2).sum(1).argmin()]
            owner[y, x] = owner[tuple(nearest)]
    return [np.where((owner == index)[..., None], rgba, 0).astype(np.uint8) for index in range(1, 2 + LETTERS)]


def _hex(rgb):
    return "#" + "".join(f"{int(c):02X}" for c in rgb)


def _bounds(alpha):
    import numpy as np

    ys, xs = np.nonzero(alpha)
    return int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())


def build_wordmark(theme):
    import numpy as np

    file, background = WORDMARKS[theme]
    rgba = remove_background(SOURCE / file, background)
    x0, x1, y0, y1 = _bounds(rgba[..., 3])
    margin = 2
    x0, y0 = max(0, x0 - margin), max(0, y0 - margin)
    x1, y1 = min(rgba.shape[1] - 1, x1 + margin), min(rgba.shape[0] - 1, y1 + margin)
    rgba = rgba[y0 : y1 + 1, x0 : x1 + 1]
    layers = split_layers(rgba)
    height, width = rgba.shape[:2]

    Image.fromarray(rgba, "RGBA").save(ASSETS / f"actualic-wordmark-{theme}.png", optimize=True)
    Image.fromarray(np.vstack(layers), "RGBA").save(
        ASSETS / f"actualic-logo-layers-{theme}.png", optimize=True
    )
    icon = _bounds(layers[0][..., 3])
    letters = [_bounds(layer[..., 3]) for layer in layers[1:]]
    colours = []
    for layer in layers[1:]:
        solid = layer[layer[..., 3] == 255][:, :3]
        colours.append(_hex(np.median(solid, axis=0)))
    return {
        "width": width,
        "height": height,
        "icon": {"x0": icon[0], "x1": icon[1], "y0": icon[2], "y1": icon[3]},
        "letters": [{"x0": box[0], "x1": box[1]} for box in letters],
        "letter_colours": colours,
    }


# Mark, icons and link preview ---------------------------------------------


def build_mark():
    """The standalone mark on a transparent square canvas, 1024 px."""
    import numpy as np

    rgb = np.asarray(Image.open(SOURCE / MARK).convert("RGB")).astype(np.float64)
    ink = rgb.max(2)
    colour = np.median(rgb[ink >= 245], axis=0).round()
    alpha = np.clip((ink - 3) / (colour.max() - 3), 0, 1)
    alpha[alpha < 0.02] = 0
    x0, x1, y0, y1 = _bounds(alpha > 0)
    side = round((max(x1 - x0, y1 - y0) + 1) * 1.04)  # 2% clear space on each side
    pixels = np.zeros((side, side, 4), np.uint8)
    pixels[..., :3] = colour.astype(np.uint8)
    top, left = (side - (y1 - y0 + 1)) // 2, (side - (x1 - x0 + 1)) // 2
    pixels[top : top + y1 - y0 + 1, left : left + x1 - x0 + 1, 3] = np.rint(
        alpha[y0 : y1 + 1, x0 : x1 + 1] * 255
    )
    mark = Image.fromarray(pixels, "RGBA").resize((1024, 1024), Image.Resampling.LANCZOS)
    mark.save(ASSETS / "actualic-mark.png", optimize=True)
    mark.resize((256, 256), Image.Resampling.LANCZOS).save(ASSETS / "actualic-mark-256.png", optimize=True)
    return mark, _hex(colour)


def tile(mark, size, *, scale, radius):
    """The mark centred on a dark tile. radius is a fraction of the size; 0 is square."""
    big = size * 4
    canvas = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).rounded_rectangle((0, 0, big - 1, big - 1), radius=int(radius * big), fill=TILE)
    inner = int(big * scale)
    canvas.alpha_composite(mark.resize((inner, inner), Image.Resampling.LANCZOS), ((big - inner) // 2,) * 2)
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def build_icons(mark):
    tile(mark, 256, scale=0.8, radius=0.22).save(ASSETS / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    tile(mark, 32, scale=0.8, radius=0.22).save(ASSETS / "favicon-32.png", optimize=True)
    tile(mark, 180, scale=0.7, radius=0).save(ASSETS / "apple-touch-icon.png", optimize=True)
    for size in (192, 512):
        tile(mark, size, scale=0.76, radius=0.22).save(ASSETS / f"icon-{size}.png", optimize=True)
    tile(mark, 512, scale=0.56, radius=0).save(ASSETS / "icon-maskable-512.png", optimize=True)


def build_preview_image():
    """1200x630 link preview: the dark wordmark over a soft purple glow."""
    import numpy as np

    width, height = 1200, 630
    yy, xx = np.mgrid[0:height, 0:width]
    distance = np.hypot((xx - width / 2) / 520, (yy - height / 2) / 330)
    glow = np.clip(1 - distance, 0, 1) ** 2 * 0.28
    base = np.array(TILE[:3], np.float64)
    pixels = base + (np.array(GLOW, np.float64) - base) * glow[..., None]
    canvas = Image.fromarray(np.rint(pixels).astype(np.uint8), "RGB").convert("RGBA")
    wordmark = Image.open(ASSETS / "actualic-wordmark-dark.png")
    target = 620
    wordmark = wordmark.resize(
        (target, round(wordmark.height * target / wordmark.width)), Image.Resampling.LANCZOS
    )
    canvas.alpha_composite(wordmark, ((width - wordmark.width) // 2, (height - wordmark.height) // 2))
    canvas.convert("RGB").save(ASSETS / "og-image.png", optimize=True)


# Generated stylesheet -----------------------------------------------------


def _pct(value):
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{text or '0'}%"


def _cycle_pct(ms):
    """A time in the loop cycle as a keyframe percentage."""
    return ms / CYCLE * 100


def _frames(*pairs):
    """Join keyframe offsets that share a block, dropping duplicates."""
    seen = []
    for offset in pairs:
        if offset not in seen:
            seen.append(offset)
    return ", ".join(_pct(offset) for offset in seen)


def logo_css(layouts):
    """Return logo.css for the measured wordmark layouts. Pure: no image work."""
    rows = 1 + LETTERS
    step_in = (REVEAL - LETTER) / (LETTERS - 1)
    step_out = (RETRACT - LETTER) / (LETTERS - 1)
    lines = [
        "/* Generated by web/brand/tools/build_brand.py. Edit the script, not this file. */",
        "/* Actualic signature logo: the wordmark extends out of the star-and-a icon",
        "   letter by letter and retracts back into it, last letter first. */",
        "",
        ".ac-logo {",
        "  position: relative;",
        "  display: inline-block;",
        "  flex: none;",
        "  width: var(--ac-logo-width, 12rem);",
        "  vertical-align: middle;",
        "}",
        ".ac-logo__icon,",
        ".ac-logo__clip,",
        ".ac-logo__glyph {",
        "  position: absolute;",
        "  inset: 0;",
        "}",
        ".ac-logo__icon,",
        ".ac-logo__glyph {",
        f"  background-size: 100% {rows * 100}%;",
        "  background-repeat: no-repeat;",
        "  background-position: 0 0;",
        "}",
    ]
    for index in range(1, rows):
        lines.append(
            f".ac-logo__glyph--{index} {{ background-position: 0 {_pct(index * 100 / (rows - 1))}; }}"
        )

    themes = {
        "dark": [".ac-logo"],
        "light": [
            ':root[data-theme="light"] .ac-logo:not(.ac-logo--on-dark)',
            ".ac-logo.ac-logo--on-light",
        ],
    }
    for theme, prefixes in themes.items():
        layout = layouts[theme]
        width, height = layout["width"], layout["height"]
        icon = layout["icon"]

        def rule(child, body, prefixes=prefixes):
            selector = ",\n".join(f"{prefix}{child}" for prefix in prefixes)
            lines.append(f"{selector} {{ {body} }}")

        lines.append("")
        lines.append(f"/* {theme} wordmark: {width} x {height} px */")
        rule("", f"aspect-ratio: {width} / {height};")
        rule(
            " :is(.ac-logo__icon, .ac-logo__glyph)",
            f'background-image: url("assets/actualic-logo-layers-{theme}.png");',
        )
        origin_x = (icon["x0"] + icon["x1"] + 1) / 2 / width * 100
        origin_y = (icon["y0"] + icon["y1"] + 1) / 2 / height * 100
        rule(" .ac-logo__icon", f"transform-origin: {_pct(origin_x)} {_pct(origin_y)};")
        for index, box in enumerate(layout["letters"], 1):
            left = max(0, box["x0"] - 1) / width * 100
            right = max(0, width - box["x1"] - 2) / width * 100
            shift = (box["x1"] - box["x0"] + 3) / width * 100
            rule(f" .ac-logo__clip--{index}", f"clip-path: inset(0 {_pct(right)} 0 {_pct(left)});")
            rule(f" .ac-logo__glyph--{index}", f"--ac-logo-shift: -{_pct(shift)};")

    hidden = "opacity: 0; transform: translateX(var(--ac-logo-shift));"
    shown = "opacity: 1; transform: none;"
    ease_out = "var(--ac-ease-out, cubic-bezier(0.22, 1, 0.36, 1))"
    ease_in = "var(--ac-ease-in, cubic-bezier(0.64, 0, 0.78, 0))"
    lines += [
        "",
        "/* Entrance: the icon settles in, then the letters follow. */",
        "@keyframes ac-logo-enter {",
        "  from { opacity: 0; transform: scale(0.82); }",
        "  to { opacity: 1; transform: none; }",
        "}",
        "@keyframes ac-logo-letter-in {",
        f"  from {{ {hidden} }}",
        f"  to {{ {shown} }}",
        "}",
        ".ac-logo--once .ac-logo__icon,",
        ".ac-logo--loop .ac-logo__icon {",
        f"  animation: ac-logo-enter {ENTER}ms {ease_out} both;",
        "}",
        ".ac-logo--once .ac-logo__glyph,",
        ".ac-logo--loop .ac-logo__glyph {",
        "  will-change: transform, opacity;",
        "}",
        ".ac-logo--once .ac-logo__glyph {",
        f"  animation: ac-logo-letter-in {LETTER}ms {ease_out} both;",
        "}",
    ]
    for index in range(1, rows):
        delay = round(ENTER + (index - 1) * step_in)
        lines.append(f".ac-logo--once .ac-logo__glyph--{index} {{ animation-delay: {delay}ms; }}")

    lines += [
        "",
        f"/* Loop: reveal {REVEAL}ms, hold {HOLD}ms, retract {RETRACT}ms (last letter first),",
        f"   rest on the icon {REST}ms. The icon entrance plays once. */",
    ]
    for index in range(1, rows):
        start_in = (index - 1) * step_in
        start_out = REVEAL + HOLD + (LETTERS - index) * step_out
        lines += [
            f"@keyframes ac-logo-cycle-{index} {{",
            f"  {_frames(0, _cycle_pct(start_in))} {{ {hidden} animation-timing-function: {ease_out}; }}",
            f"  {_frames(_cycle_pct(start_in + LETTER), _cycle_pct(start_out))} {{ {shown} animation-timing-function: {ease_in}; }}",
            f"  {_frames(_cycle_pct(start_out + LETTER), 100)} {{ {hidden} }}",
            "}",
            f".ac-logo--loop .ac-logo__glyph--{index} {{",
            f"  animation: ac-logo-cycle-{index} {CYCLE}ms linear {ENTER}ms infinite both;",
            "}",
        ]

    lines += [
        "",
        "/* Soft brand glow for hero placements. */",
        ".ac-logo--glow {",
        "  filter: drop-shadow(0 0 1.75rem rgb(126 37 235 / 0.32));",
        "}",
        ':root[data-theme="light"] .ac-logo--glow:not(.ac-logo--on-dark),',
        ".ac-logo--glow.ac-logo--on-light {",
        "  filter: drop-shadow(0 0 1.25rem rgb(122 39 236 / 0.12));",
        "}",
        "",
        "/* logo.js pauses animations while the logo is off-screen or the tab is hidden. */",
        ".ac-logo.is-paused .ac-logo__icon,",
        ".ac-logo.is-paused .ac-logo__glyph {",
        "  animation-play-state: paused;",
        "}",
        "",
        "/* Reduced motion: the complete wordmark, without animation. */",
        "@media (prefers-reduced-motion: reduce) {",
        "  .ac-logo .ac-logo__icon,",
        "  .ac-logo .ac-logo__glyph {",
        "    animation: none !important;",
        "  }",
        "}",
        "",
    ]
    return "\n".join(lines)


def main():
    ASSETS.mkdir(exist_ok=True)
    layouts = {theme: build_wordmark(theme) for theme in WORDMARKS}
    mark, mark_colour = build_mark()
    build_icons(mark)
    build_preview_image()
    layouts["mark_colour"] = mark_colour
    (ASSETS / "logo-layout.json").write_text(json.dumps(layouts, indent=2) + "\n", encoding="utf-8")
    (BRAND / "logo.css").write_text(logo_css(layouts), encoding="utf-8", newline="\n")
    for theme in WORDMARKS:
        layout = layouts[theme]
        print(theme, f"{layout['width']}x{layout['height']}", "letters", layout["letter_colours"])
    print("mark", mark_colour)


if __name__ == "__main__":
    main()
