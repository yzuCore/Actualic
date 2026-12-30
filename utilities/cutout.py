import hashlib
import threading
from io import BytesIO

from PIL import Image, ImageFilter, ImageOps

from core.paths import RUNTIME
from utilities.picture_effects import NeedsNumpy

ADDRESS = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx"
MD5 = "8e83ca70e441ab06c318d82300c84806"
MODEL = RUNTIME / "models" / "u2netp.onnx"
SIDE = 320
MOST = 1400
MAX_PIXELS = 24_000_000
one_at_a_time = threading.Lock()


class NothingToCut(ValueError):
    pass


def installed():
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return MODEL.is_file()


def subject(image):
    import numpy as np
    import onnxruntime

    raw = MODEL.read_bytes()
    if hashlib.md5(raw, usedforsecurity=False).hexdigest() != MD5:
        raise OSError("The background model isn't the file that was pinned.")
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    session = onnxruntime.InferenceSession(raw, options, providers=["CPUExecutionProvider"])
    pixels = np.asarray(image.resize((SIDE, SIDE), Image.Resampling.LANCZOS), dtype=np.float32)
    pixels = (pixels / max(pixels.max(), 1e-6) - (0.485, 0.456, 0.406)) / (0.229, 0.224, 0.225)
    pixels = pixels.astype(np.float32).transpose(2, 0, 1)[np.newaxis]
    found = session.run(None, {session.get_inputs()[0].name: pixels})[0][0, 0]
    if found.max() < 0.3:
        raise NothingToCut
    found = (found - found.min()) / max(found.max() - found.min(), 1e-6)
    return Image.fromarray((found * 255).astype(np.uint8))


def plain_background(image):
    import numpy as np

    small = np.asarray(image.resize((SIDE, SIDE), Image.Resampling.BILINEAR), dtype=np.int16)
    edge = np.concatenate((small[0], small[-1], small[:, 0], small[:, -1]))
    near = np.abs(small - np.median(edge, axis=0)).max(axis=2) <= 26
    if np.concatenate((near[0], near[-1], near[:, 0], near[:, -1])).mean() < 0.8:
        raise NothingToCut
    outside = np.zeros_like(near)
    outside[0], outside[-1], outside[:, 0], outside[:, -1] = near[0], near[-1], near[:, 0], near[:, -1]
    while True:
        grown = outside.copy()
        grown[1:] |= outside[:-1]
        grown[:-1] |= outside[1:]
        grown[:, 1:] |= outside[:, :-1]
        grown[:, :-1] |= outside[:, 1:]
        grown &= near
        if (grown == outside).all():
            break
        outside = grown
    if outside.mean() > 0.98:
        raise NothingToCut
    return Image.fromarray(np.where(outside, 0, 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3))


def cut_out(raw):
    try:
        import numpy  # noqa: F401
    except ImportError:
        raise NeedsNumpy from None

    with Image.open(BytesIO(raw), formats=["GIF", "PNG", "JPEG", "WEBP"]) as incoming:
        if not 0 < incoming.width * incoming.height <= MAX_PIXELS:
            raise ValueError("Image exceeds the pixel limit")
        image = ImageOps.exif_transpose(incoming).convert("RGBA")
    image.thumbnail((MOST, MOST), Image.Resampling.LANCZOS)
    solid = Image.new("RGB", image.size, "#ffffff")
    solid.paste(image, mask=image)
    with one_at_a_time:
        mask = subject(solid) if installed() else plain_background(solid)
    mask = mask.resize(image.size, Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(1))
    clear = Image.new("L", image.size)
    image.putalpha(Image.composite(image.getchannel("A"), clear, mask))
    output = BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return output, "actualic-cutout.png"
