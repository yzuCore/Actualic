import json
from base64 import b64decode
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

SCENE = Path(__file__).with_name("billboard-city.json")
SHAPE = 2.04
STEP = 100


def installed():
    return SCENE.is_file()


def seen(picture, frame):
    left, top, right, bottom = frame["box"]
    size = min(picture.width, round(frame["wide"] * 1.4)), min(picture.height, round(frame["wide"] * 1.4 / SHAPE))
    a, b, c, d, e, f, g, h = frame["place"]
    c, f, one = a * left + b * top + c, d * left + e * top + f, g * left + h * top + 1
    numbers = [value * size[0] / one for value in (a, b, c)] + [value * size[1] / one for value in (d, e, f)] + [g / one, h / one]
    edge = 4
    small = picture.resize(size, Image.Resampling.LANCZOS)
    padded = small.resize((size[0] + edge * 2, size[1] + edge * 2), Image.Resampling.NEAREST, (0, 0, *size))
    padded.paste(small, (edge, edge))
    moved = [numbers[at] + edge * numbers[6 + at % 3] if at % 3 < 2 else numbers[at] + edge for at in range(6)] + numbers[6:]
    return padded.transform((right - left, bottom - top), Image.Transform.PERSPECTIVE, moved, Image.Resampling.BICUBIC)


def drive_past(frames):
    tall = 420
    pictures = [ImageOps.fit(frame, (round(tall * SHAPE), tall), Image.Resampling.LANCZOS) for frame in frames[:60]]
    finished = []
    for number, frame in enumerate(json.loads(SCENE.read_text(encoding="utf-8"))["frames"]):
        scene = Image.open(BytesIO(b64decode(frame["scene"]))).convert("RGB")
        if "box" in frame:
            light, dark, mask = (Image.open(BytesIO(b64decode(frame[kind]))) for kind in ("light", "dark", "mask"))
            picture = seen(pictures[number % len(pictures)], frame)
            lit = Image.merge("RGB", [Image.composite(*bands) for bands in zip(light.split(), dark.split(), picture.split())])
            scene.paste(lit, frame["box"][:2], mask.convert("L"))
        finished.append(scene)
    return finished, [STEP] * len(finished)
