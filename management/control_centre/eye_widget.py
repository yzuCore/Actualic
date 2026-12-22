"""Reusable Textual widget for the procedural eye."""

import math
import os
import time
from collections import deque

import numpy as np
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip
from textual.widget import Widget

from management.control_centre import eye
from management.control_centre.palette import BG, DIM

BG_COLOR = Color.parse(BG)

QUALITY = {  # name: (detail, frames per second, colour bits dropped)
    "high": (2, 20, 2),
    "medium": (1, 24, 3),
    "low": (0, 15, 4),
}
DRIFT = {"high": 10, "medium": 4, "low": 2}  # frames a second while only the scene behind the eye moves
BG_RGB = np.array(BG_COLOR.triplet, np.int32)


def cell_aspect():
    """Character cell height over width. Most terminal fonts are close to 2."""
    try:
        return min(2.6, max(1.5, float(os.environ.get("ACTUALIC_CELL_ASPECT", "2.0"))))
    except ValueError:
        return 2.0


class EyeView(Widget):
    """Draws the eye. Any failure here stops the animation and nothing else."""

    DEFAULT_CSS = "EyeView { width: 1fr; height: 1fr; }"

    def __init__(self, motion, *, on_failure=None, on_quality=None, **kwargs):
        super().__init__(**kwargs)
        self.motion = motion
        self.on_failure = on_failure
        self.on_quality = on_quality
        self.quality = "high"
        self.auto_quality = True
        self.strips = []
        self.last_key = None
        self.last_tick = time.monotonic()
        self.costs = deque(maxlen=30)
        self.failed = None
        self.timer = None
        self.styles_cache = {}
        self.aspect = cell_aspect()
        self.frame = None  # the last picture drawn, for finding the pupil

    def on_mount(self):
        self.set_quality(self.quality)

    def set_quality(self, name):
        self.quality = name
        detail, fps, _ = QUALITY[name]
        self.motion.detail = detail
        if self.motion.reduced_motion:
            fps = min(fps, 12)
        if self.timer:
            self.timer.stop()
        self.timer = self.set_interval(1 / fps, self.tick)
        self.last_key = None

    def tick(self):
        if self.failed:
            return
        now = time.monotonic()
        dt, self.last_tick = now - self.last_tick, now
        try:
            self.motion.update(dt)
            look = self.motion.look()
            width, height = self.size.width, self.size.height
            key = self._key(look, width, height)
            if key == self.last_key:
                return
            self.last_key = key
            started = time.perf_counter()
            frame = eye.render(width, height, look, self.motion.t, aspect=self.aspect)
            self.frame = frame
            self.strips = self._strips(frame)
            self._measure(time.perf_counter() - started)
            self.refresh()
        except Exception as error:  # the console must keep working without the picture
            self.failed = type(error).__name__
            self.strips = []
            self.refresh()
            if self.on_failure is not None:
                self.on_failure(self.failed)

    def _key(self, look, width, height):
        """Frames that would look the same are skipped, which matters most over SSH."""
        a = self.motion
        pace = QUALITY[self.quality][1] if a.animating() else DRIFT[self.quality] if a.drifting() else 2
        clock = round(a.t * pace)
        rounded = tuple(round(v, 3) if isinstance(v, float) else v for k, v in vars(look).items() if k != "seed")
        return (width, height, clock, rounded)

    def _measure(self, cost):
        self.costs.append(cost)
        if not self.auto_quality or len(self.costs) < self.costs.maxlen:
            return
        budget = 1 / QUALITY[self.quality][1]
        if sum(self.costs) / len(self.costs) > budget * 0.65 and self.quality != "low":
            self.set_quality({"high": "medium", "medium": "low"}[self.quality])
            self.costs.clear()
            if self.on_quality is not None:
                self.on_quality(self.quality)

    def _style(self, key):
        style = self.styles_cache.get(key)
        if style is None:
            front, behind = key & 0xFFFFFF, key >> 24
            style = Style(color=Color.from_rgb(front >> 16, (front >> 8) & 255, front & 255),
                          bgcolor=Color.from_rgb(behind >> 16, (behind >> 8) & 255, behind & 255))
            if len(self.styles_cache) > 16384:
                self.styles_cache.clear()
            self.styles_cache[key] = style
        return style

    def _strips(self, frame):
        drop = QUALITY[self.quality][2]
        rgb = (frame.rgb >> drop << drop).astype(np.int64)
        keys = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
        # A space shows only the background, so it takes its neighbour's colour and the run continues.
        blank = frame.chars == " "
        height, width = keys.shape
        idx = np.where(blank, 0, np.arange(width))
        np.maximum.accumulate(idx, axis=1, out=idx)
        keys = np.take_along_axis(keys, idx, axis=1)
        behind = np.broadcast_to(BG_RGB, (*keys.shape, 3)).astype(np.int64)
        if frame.bg is not None:
            # The tone behind is soft, so it can be coarser than the characters, which keeps the runs long.
            behind = np.minimum(255, behind + (frame.bg >> 3 << 3))
        keys = keys | (behind[..., 0] << 40) | (behind[..., 1] << 32) | (behind[..., 2] << 24)
        strips = []
        for y in range(height):
            row = keys[y]
            text = "".join(frame.chars[y])
            cuts = np.flatnonzero(row[1:] != row[:-1]) + 1
            starts = [0, *cuts.tolist()]
            ends = [*cuts.tolist(), width]
            strips.append(Strip([Segment(text[s:e], self._style(int(row[s]))) for s, e in zip(starts, ends)], width))
        return strips

    def render_line(self, y):
        width = self.size.width
        if self.failed:
            if y == self.size.height // 2:
                message = f"eye renderer stopped ({self.failed}); console still working"[:width]
                pad = max(0, (width - len(message)) // 2)
                return Strip([Segment(" " * pad + message, Style(color=DIM, bgcolor=BG))])
            return Strip.blank(width, Style(bgcolor=BG))
        if y < len(self.strips) and self.strips[y].cell_length == width:
            return self.strips[y]
        return Strip.blank(width, Style(bgcolor=BG))

    def gaze_towards(self, x, y):
        region = self.region
        if not region.width or not region.height:
            return None
        dx = (x - (region.x + region.width / 2)) / (region.width / 2)
        dy = (y - (region.y + region.height / 2)) / (region.height / 2)
        return math.tanh(dx * 1.3), math.tanh(dy * 1.3)

    def pupil_cell(self):
        """Screen cell at the middle of the drawn pupil: the darkest patch near the centre of the eye."""
        dark = self._dark_patch()
        if dark is None:
            return None
        ys, xs = np.nonzero(dark)
        return self.region.x + int(xs.mean()), self.region.y + int(ys.mean())

    def pupil_at(self, x, y, reach=1):
        """True when screen cell (x, y) is on the drawn pupil, or within `reach` cells of it."""
        dark = self._dark_patch()
        if dark is None:
            return False
        cx, cy = x - self.region.x, y - self.region.y
        return bool(dark[max(0, cy - reach):cy + reach + 1, max(0, cx - reach):cx + reach + 1].any())

    def _dark_patch(self):
        """The pupil is drawn as the darkest cells, often blanks, so take the dark patch nearest the centre."""
        frame = self.frame
        if frame is None or self.failed or frame.rgb.shape[:2] != (self.size.height, self.size.width):
            return None
        light = frame.rgb.max(-1).astype(np.int32)
        height, width = light.shape
        ys, xs = np.mgrid[0:height, 0:width]
        middle = (np.abs(xs - width / 2) < width * 0.3) & (np.abs(ys - height / 2) < height * 0.35)
        if not middle.any():
            return None
        dark = middle & (light <= light[middle].min() + 30)
        best, best_distance = None, None
        seen = np.zeros_like(dark)
        for start in zip(*np.nonzero(dark)):
            if seen[start]:
                continue
            patch, todo = [], [start]
            seen[start] = True
            while todo:
                y, x = todo.pop()
                patch.append((y, x))
                for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                    if 0 <= ny < height and 0 <= nx < width and dark[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        todo.append((ny, nx))
            py, px = np.mean(patch, axis=0)
            distance = (px - width / 2) ** 2 + ((py - height / 2) * 2) ** 2
            if len(patch) >= 3 and (best_distance is None or distance < best_distance):
                best, best_distance = patch, distance
        if best is None:
            return None
        out = np.zeros_like(dark)
        out[tuple(np.array(best).T)] = True
        return out

    def on_resize(self, event):
        self.last_key = None
