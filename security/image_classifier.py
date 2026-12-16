"""The image model: installing it, preparing pictures and reading its answer. Runs on this machine only."""

import hashlib
import urllib.request
from io import BytesIO
from pathlib import Path

from core.paths import RUNTIME

MODEL_REPO = "OwenElliott/image-safety-classifier-xs"
MODEL_REVISION = "2b33625727f94d117e9896bec2521d8fa030caa2"
MODEL_FILE = "onnx/image-safety-classifier-xs.onnx"
MODEL_SHA256 = "8c28c49d9075f3ad15ebdc2961f02d5b3f99be944815b848b49c9f0e6f3fb689"
MODEL_SIZE = 13137569
MODEL_PATH = RUNTIME / "models" / "image-safety-classifier-xs.onnx"
CLASSES = ("NSFL", "NSFW", "SFW")
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_SIDE = 12_000
NSFL_THRESHOLD = 0.90


class ImageSafetyUnavailable(RuntimeError):
    pass


def install_model(path=MODEL_PATH):
    """Download the pinned model revision and verify it before saving."""
    url = f"https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{MODEL_FILE}"
    with urllib.request.urlopen(url, timeout=30) as reply:
        data = reply.read(MODEL_SIZE + 1)
    if len(data) != MODEL_SIZE or hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("The downloaded model doesn't match the pinned SHA-256.")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)
    return path


def prepare(data):
    """Decode one image within fixed bounds into a 1×3×224×224 array of 0–255 floats."""
    from PIL import Image

    if len(data) > MAX_BYTES:
        raise ValueError("too large")
    try:
        image = Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP", "GIF"))
    except Image.DecompressionBombError:
        raise ValueError("too many pixels") from None
    with image:
        if image.format not in {"PNG", "JPEG", "WEBP", "GIF"}:
            raise ValueError("unsupported format")
        width, height = image.size
        if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
            raise ValueError("too many pixels")
        if image.format == "JPEG":
            image.draft("RGB", (448, 448))  # Decode a reduced JPEG directly.
        image.seek(0)  # Animated images: first frame only.
        frame = image.convert("RGB").resize((224, 224), Image.BILINEAR)
    import numpy as np  # Optional (config/requirements-image.txt); only needed past the bounds checks.

    return np.asarray(frame, dtype=np.float32).transpose(2, 0, 1)[np.newaxis]


class Classifier:
    def __init__(self, path=MODEL_PATH):
        self.path = Path(path)
        self.session = None

    def available(self):
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
        except ImportError:
            return False
        return self.path.is_file()

    def load(self):
        if self.session is not None:
            return self.session
        if not self.available():
            raise ImageSafetyUnavailable("The image model isn't installed on this Actualic instance.")
        data = self.path.read_bytes()
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise ImageSafetyUnavailable("The installed image model doesn't match its pinned SHA-256.")
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
        return self.session

    def classify(self, data):
        pixels = prepare(data)
        probabilities = self.load().run(None, {"image": pixels})[0][0]
        return {name: float(value) for name, value in zip(CLASSES, probabilities)}


def verdict(scores, threshold):
    """The category staff should review, or None."""
    if scores.get("NSFW", 0) >= threshold:
        return "Possible NSFW", scores["NSFW"]
    if scores.get("NSFL", 0) >= max(threshold, NSFL_THRESHOLD):
        return "Possible graphic violence", scores["NSFL"]
    return None
