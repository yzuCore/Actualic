import base64
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import io
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from management.control_centre.animator import Animator, Mood  # noqa: E402
from management.control_centre.eye import render  # noqa: E402

COLUMNS, ROWS, FONT = 92, 25, 10
FRAMES, EVERY = 30, 0.12
COLOURS, SAME = 40, 26
BACK = (24, 14, 38)
PURPLE = (0.62, 0.25, 1.0)
CLIPS = {
    "calm": (Mood.ONLINE, PURPLE, "original", {4: (0.55, -0.1), 14: (-0.55, 0.05), 22: (0.0, 0.0)}),
    "alert": (Mood.ERROR, None, "original", {3: (-0.6, 0.1), 10: (0.6, 0.1), 18: (0.0, 0.0)}),
    "maintenance": (Mood.MAINTENANCE, None, "mechanical", {5: (0.2, 0.3), 18: (-0.2, 0.3)}),
    "reading": (Mood.TESTING, None, "binary", {1: (-0.6, 0.1), 8: (0.0, 0.1), 14: (0.6, 0.1), 21: (-0.6, 0.3), 26: (0.3, 0.3)}),
    "welcome": (Mood.STARTING, (1.0, 0.45, 0.85), "oracle", {2: (0.0, -0.35), 12: (0.0, 0.2), 20: (0.0, 0.0)}),
    "sad": (Mood.LOST, (0.45, 0.55, 0.95), "original", {2: (0.0, 0.7), 16: (-0.3, 0.7)}),
}


def draw(name):
    mood, iris, theme, moves = CLIPS[name]
    font = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", FONT)
    wide, tall = font.getlength("M"), FONT + 1
    eye = Animator(seed=7)
    eye.set_theme(theme, immediately=True)
    eye.set_background("auto")
    eye.set_mood(mood)
    for _ in range(40):
        eye.update(0.1)
    eye.next_saccade = eye.next_blink = 1e9
    frames, shown = [], None
    for number in range(FRAMES):
        if number in moves:
            eye.look_at(*moves[number], seconds=9)
        if number == (24 if name != "alert" else 27):
            eye.blink_at = eye.t
        for _ in range(3):
            eye.update(EVERY / 3)
        look = eye.look()
        if iris:
            look = replace(look, iris=iris)
        if name == "welcome":
            look = replace(look, pulse=(number % 15) / 15)
        if name == "sad":
            look = replace(look, flicker=1.0, tint=None, openness=min(look.openness, 0.55))
        drawn = render(COLUMNS, ROWS, look, eye.t, aspect=tall / wide)
        fill = drawn.bg if drawn.bg is not None else np.zeros_like(drawn.rgb)
        now = [drawn.chars.copy(), drawn.rgb.astype(int), fill.astype(int)]
        now[1][now[0] == " "] = 0
        if shown is not None:
            still = (abs(now[1] - shown[1]).max(-1) < SAME) & (abs(now[2] - shown[2]).max(-1) < SAME)
            for part, before in zip(now, shown):
                part[still] = before[still]
        shown = now
        chars, rgb, fill = now
        picture = Image.new("RGB", (round(COLUMNS * wide), ROWS * tall), BACK)
        pen = ImageDraw.Draw(picture)
        for row in range(ROWS):
            for column in range(COLUMNS):
                x, y = column * wide, row * tall
                if fill[row, column].max() > 6:
                    pen.rectangle((x, y, x + wide, y + tall), fill=tuple(max(a, int(b)) for a, b in zip(BACK, fill[row, column])))
                if chars[row, column] != " ":
                    pen.text((x, y), str(chars[row, column]), font=font, fill=tuple(int(v) for v in rgb[row, column]))
        frames.append(picture)
    sheet = Image.new("RGB", (frames[0].width, frames[0].height * 6))
    for index in range(6):
        sheet.paste(frames[index * 5], (0, index * frames[0].height))
    palette = sheet.quantize(COLOURS, method=Image.Quantize.MEDIANCUT)
    small = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    out = io.BytesIO()
    small[0].save(out, "GIF", save_all=True, append_images=small[1:], duration=round(EVERY * 1000), loop=0, optimize=True,
                  disposal=1)
    return name, out.getvalue()


def main():
    with ProcessPoolExecutor(6) as pool:
        clips = dict(pool.map(draw, CLIPS))
    if len(sys.argv) > 1:
        for name, data in clips.items():
            (Path(sys.argv[1]) / f"{name}.gif").write_bytes(data)
    out = ROOT / "utilities/owner-eye.json"
    out.write_text(json.dumps({name: base64.b64encode(data).decode() for name, data in clips.items()}, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    print({name: len(data) for name, data in clips.items()}, out.stat().st_size)


if __name__ == "__main__":
    main()
