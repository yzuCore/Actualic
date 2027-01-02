import time
from dataclasses import dataclass, field
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps

FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
MAX_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_SIDE = 12_000
MAX_FRAMES = 2_000
MAX_TOTAL_PIXELS = 500_000_000
MAX_SECONDS = 20.0
KEEP = 24
EXTRA = 8
BACKGROUND = (49, 51, 56)

SAME = 6.0
LOOSE = 40.0
PRINT = 80
SHAPE_BITS, COLOUR_STEP = 24, 26


class UnreadablePicture(ValueError):
    counted_as = "unreadable"


@dataclass
class Frame:
    index: int
    tiny: np.ndarray
    print: bytes
    views: dict
    extra: bool = False


@dataclass
class Picture:
    frames: list = field(default_factory=list)
    total: int = 0
    complete: bool = True


def flatten(image):
    if image.has_transparency_data:
        clear = image.convert("RGBA")
        solid = Image.new("RGB", clear.size, BACKGROUND)
        solid.paste(clear, mask=clear)
        return solid
    return image.convert("RGB")


def differences(tiny, others):
    cells = np.abs(tiny.astype(np.int16) - np.stack(others)).max(axis=3).reshape(len(others), 256)
    return np.partition(cells, 192, axis=1)[:, 192:].mean(axis=1)


def fingerprint(picture, tiny):
    grey = np.asarray(picture.convert("L").resize((17, 16), Image.Resampling.BOX), dtype=np.int16)
    shape = np.packbits(grey[:, 1:] > grey[:, :-1] + 2)
    colour = tiny.reshape(4, 4, 4, 4, 3).mean(axis=(1, 3)).astype(np.uint8)
    return shape.tobytes() + colour.tobytes()


def alike(prints, known):
    one = np.frombuffer(prints, np.uint8).reshape(-1, 1, PRINT)
    two = np.frombuffer(known, np.uint8).reshape(1, -1, PRINT)
    bits = np.bitwise_count(one[..., :32] ^ two[..., :32]).sum(axis=2, dtype=np.int32)
    colour = np.abs(one[..., 32:].astype(np.int16) - two[..., 32:]).max(axis=2)
    detailed = np.bitwise_count(one[..., :32]).sum(axis=2, dtype=np.int32) >= 24
    return (bits <= SHAPE_BITS) & (colour <= COLOUR_STEP) & detailed


class Spread:
    def __init__(self, sides, most=KEEP):
        self.sides, self.most, self.gap, self.kept = sides, most, SAME, []
        self.seen, self.extras, self.passed, self.step = set(), [], 0, 1
        self.table = np.full((most + 1, most + 1), np.inf)

    @property
    def frames(self):
        return sorted(self.kept + self.extras, key=lambda frame: frame.index)

    def frame(self, index, picture, tiny, extra=False):
        views = {side: picture.resize((side, side), Image.Resampling.BILINEAR) for side in self.sides}
        return Frame(index, tiny, fingerprint(picture, tiny), views, extra)

    def add_extra(self, index, picture, tiny):
        if self.passed % self.step == 0:
            self.extras.append(self.frame(index, picture, tiny, extra=True))
            if len(self.extras) > EXTRA:
                self.extras, self.step = self.extras[::2], self.step * 2
        self.passed += 1

    def add(self, index, picture):
        same = hash(picture.tobytes())
        if same in self.seen:
            return
        self.seen.add(same)
        tiny = np.asarray(picture.resize((16, 16), Image.Resampling.BOX))
        count = len(self.kept)
        if count:
            away = differences(tiny, [frame.tiny for frame in self.kept])
            if away.min() <= self.gap:
                self.add_extra(index, picture, tiny)
                return
            self.table[count, :count] = away
        self.kept.append(self.frame(index, picture, tiny))
        if len(self.kept) > self.most:
            newer = int(self.table.argmin()) // len(self.table)
            self.gap = float(self.table[newer].min())
            del self.kept[newer]
            left = [at for at in range(self.most + 1) if at != newer]
            self.table[:self.most, :self.most] = self.table[np.ix_(left, left)]
            self.table[self.most] = np.inf


def check_size(image):
    width, height = image.size
    if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
        raise UnreadablePicture("The picture has too many pixels.")
    return width * height


def read(data, sides=(224,), *, clock=time.monotonic):
    if len(data) > MAX_BYTES:
        raise UnreadablePicture("The file is too large.")
    result, spread, started = Picture(), Spread(sides), clock()
    try:
        with Image.open(BytesIO(data), formats=FORMATS) as image:
            pixels = check_size(image)
            moving = getattr(image, "is_animated", False)
            if image.format == "JPEG":
                image.draft("RGB", (2 * max(sides), 2 * max(sides)))
            while True:
                spread.add(result.total, flatten(image) if moving else flatten(ImageOps.exif_transpose(image)))
                result.total += 1
                if not moving:
                    break
                if (result.total >= MAX_FRAMES or pixels * (result.total + 1) > MAX_TOTAL_PIXELS
                        or clock() - started > MAX_SECONDS):
                    result.complete = result.total >= image.n_frames
                    break
                try:
                    image.seek(result.total)
                except EOFError:
                    break
    except UnreadablePicture:
        raise
    except Image.DecompressionBombError:
        raise UnreadablePicture("The picture has too many pixels.") from None
    except (OSError, ValueError, SyntaxError, IndexError) as problem:
        if not result.total:
            raise UnreadablePicture("That isn't a PNG, JPEG, WebP or GIF that can be opened.") from problem
        result.complete = False
    result.frames = spread.frames
    result.complete = result.complete and spread.gap <= LOOSE
    return result
