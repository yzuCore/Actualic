from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np

from . import eye_backgrounds, eye_classic
from .eye_forms import FORMS, Scene
from .eye_text import CHARSET, GLYPHS, Frame, blank, tear, to_frame

__all__ = ("CHARSET", "GLYPHS", "Frame", "Look", "blank", "render")
SHADE = (0.0, 0.42, 0.50)
FULL_DETAIL_CELLS = 7200
BACKDROP_SHADE = 0.45


@dataclass(frozen=True)
class Look:
    gaze_x: float = 0.0
    gaze_y: float = 0.0
    openness: float = 1.0
    squint: float = 0.0
    pupil: float = 1.0
    iris: tuple = (0.40, 0.86, 0.58)
    accent: tuple | None = None
    glow: float = 0.0
    scan: float | None = None
    glitch: float = 0.0
    flicker: float = 1.0
    tint: tuple | None = None
    veins: float = 0.55
    detail: int = 2
    seed: int = 0
    theme: str = "original"
    theme_from: str = "original"
    theme_mix: float = 1.0
    still: bool = False
    form: str = "human"
    background: str = "none"
    backdrop: float = 1.0
    pulse: float | None = None


_last = {"key": None, "drawn": None}


def _draw_form(scene, t):
    settled = {name: round(value * 250) / 250 for name, value in vars(scene.look).items()
               if isinstance(value, float) and name != "theme_mix"}
    look = replace(scene.look, **settled)
    scene = replace(scene, look=look)
    if look.form not in ("human", "feline", "dragon") or look.scan is not None or not (
            look.theme == look.theme_from == "original"):
        return FORMS[look.form](scene)
    plain = replace(look, background="none", backdrop=1.0, glitch=0.0, flicker=1.0, tint=None, seed=0, pulse=None, still=False)
    key = (scene.width, scene.height, scene.X.size, scene.Y.size, plain, scene.rim.tobytes())
    if key != _last["key"]:
        _last.update(key=key, drawn=FORMS[look.form](replace(scene, look=plain)))
    return _last["drawn"]


@lru_cache(maxsize=6)
def _pixels(width, height, aspect, scale=1.0):
    columns, rows = max(1, round(width * 2 * scale)), max(1, round(height * 3 * scale))
    x = (np.arange(columns, dtype=np.float32)[None, :] + 0.5) * (width / columns) - width / 2
    y = ((np.arange(rows, dtype=np.float32)[:, None] + 0.5) * (height / rows) - height / 2) * aspect
    return x, y


@lru_cache(maxsize=8)
def _between(small, large):
    place = np.clip((np.arange(large, dtype=np.float32) + 0.5) * (small / large) - 0.5, 0, small - 1)
    first = place.astype(np.int64)
    return first, np.minimum(first + 1, small - 1), (place - first).astype(np.float32)


def _enlarge(image, rows, columns):
    for axis, size in ((0, rows), (1, columns)):
        first, second, part = _between(image.shape[axis], size)
        part = part.reshape([-1 if i == axis else 1 for i in range(image.ndim)])
        near = image.take(first, axis)
        image = near + (image.take(second, axis) - near) * part
    return image


def _classic(width, height, look, t, aspect, charset):
    frame = eye_classic.render(width, height, look, t, aspect, charset)
    if look.background not in eye_backgrounds.BACKGROUNDS or look.backdrop <= 0:
        return frame
    scene, letters = eye_backgrounds.draw(look.background, width, height, aspect, t, look.iris)
    scene = (scene * look.backdrop * look.flicker).astype(np.float32)
    behind = to_frame(scene.repeat(3, 0).repeat(2, 1), BACKDROP_SHADE * SHADE[min(2, max(0, int(look.detail)))], charset)
    if letters is not None:
        np.copyto(behind.chars, letters, where=(letters != "") & (scene.max(-1) > 0.05))
    half = min(0.42 * width, 0.52 * height * aspect)
    x = (np.arange(width) + 0.5 - width / 2) / half
    y = (np.arange(height) + 0.5 - height / 2)[:, None] * aspect / (0.70 * half)
    around = (frame.chars == " ") & (x * x + y * y > 1)
    np.copyto(behind.chars, frame.chars, where=~around)
    np.copyto(behind.rgb, frame.rgb, where=~around[..., None])
    if behind.bg is not None:
        behind.bg[~around] = 0
    return behind


def render(width, height, look, t=0.0, aspect=2.0, charset=CHARSET):
    if width < 12 or height < 6:
        return blank(width, height)
    if look.still:
        t = 0.0
    width, height, aspect = int(width), int(height), round(float(aspect), 2)
    if look.form == "classic":
        return _classic(width, height, look, float(t), aspect, charset)
    x, y = _pixels(width, height, aspect)
    scale = min(1.0, (FULL_DETAIL_CELLS / (width * height)) ** 0.5)
    behind = look.background in eye_backgrounds.BACKGROUNDS and look.backdrop > 0
    rim = eye_backgrounds.rim_light(look.background if behind else "none", look.iris) * (0.35 + 0.65 * behind)
    grid = _pixels(width, height, aspect, scale)
    picture, cover = _draw_form(Scene(*grid, width, height * aspect, look, float(t), rim.astype(np.float32)), t)
    if scale < 1:
        cover = np.broadcast_to(cover, (grid[1].size, grid[0].size))
        picture, cover = (_enlarge(part, height * 3, width * 2) for part in (picture, cover))

    letters, shade = None, SHADE[min(2, max(0, int(look.detail)))]
    if behind:
        scene, letters = eye_backgrounds.draw(look.background, width, height, aspect, float(t), look.iris)
        if look.background == "storm" and not look.still:
            picture = picture * (1 + 0.9 * eye_backgrounds.flash(t))
        scene = (scene * look.backdrop).astype(np.float32)
        gone = 1 - np.clip(cover, 0, 1)
        picture = picture + scene.repeat(3, 0).repeat(2, 1) * gone[..., None]
        clear = gone.reshape(height, 3, width, 2).mean((1, 3))
        shade = shade * (1 - (1 - BACKDROP_SHADE) * clear)
        if letters is not None:
            clear = clear > 0.6
            letters = np.where(clear & (scene.max(-1) > 0.05), letters, "")

    if look.pulse is not None:
        away = np.hypot(x, y) / (0.62 * width)
        wave = np.exp(-((away - 1.1 * look.pulse - 0.12) / 0.05) ** 2) * (1 - look.pulse) ** 1.5
        picture = picture + np.array(look.iris, np.float32) * (0.75 * wave * (1 - 0.7 * np.clip(cover, 0, 1)))[..., None]

    picture = picture * look.flicker
    if look.tint is not None:
        amount = float(np.clip(1 - look.flicker, 0, 1))
        strength = picture.max(-1, keepdims=True)
        picture = picture * (1 - amount) + np.array(look.tint, np.float32) * strength * amount

    frame = to_frame(picture, shade, charset)
    if letters is not None:
        np.copyto(frame.chars, letters, where=letters != "")
    if look.glitch > 0:
        tear(frame.chars, frame.rgb, look.glitch, t, look.seed)
    return frame
