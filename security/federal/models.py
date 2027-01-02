import hashlib
import os
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RETRY = 60


class ModelUnavailable(RuntimeError):
    counted_as = "no_model"


def trail(problem):
    steps = []
    while problem is not None and len(steps) < 4:
        at = problem.__traceback__
        while at is not None and at.tb_next is not None:
            at = at.tb_next
        where = f" at {Path(at.tb_frame.f_code.co_filename).name}:{at.tb_lineno}" if at else ""
        steps.append(type(problem).__name__ + where)
        problem = problem.__cause__
    return ", caused by ".join(steps)


@dataclass(frozen=True)
class Spec:
    name: str
    repo: str
    revision: str
    file: str
    sha256: str
    size: int
    licence: str
    classes: tuple
    side: int = 224
    raw_scores: bool = False
    centred: bool = False

    @property
    def version(self):
        return self.sha256[:12]

    @property
    def url(self):
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{self.file}"


SPECS = {spec.name: spec for spec in (
    Spec("small", "OwenElliott/image-safety-classifier-xs", "2b33625727f94d117e9896bec2521d8fa030caa2",
         "onnx/image-safety-classifier-xs.onnx", "8c28c49d9075f3ad15ebdc2961f02d5b3f99be944815b848b49c9f0e6f3fb689",
         13_137_569, "MIT", ("gore", "nsfw", None)),
    Spec("large", "OwenElliott/image-safety-classifier-l", "a45ace3b3c9ab19aa8c777377c00c3c8a88fc92a",
         "onnx/image-safety-classifier-l.onnx", "1430a5ec72b5f81165b19f352c7183765177b91723c4073df302231de3d91ff3",
         111_121_598, "MIT", ("gore", "nsfw", None)),
    Spec("independent", "AdamCodd/vit-base-nsfw-detector", "8587de998f441aac03fdd57a85d2e4cb808c7d64",
         "onnx/model_int8.onnx", "d25aa73fe1eec78459e35ff911e2af98f652ee919b48d9c54316c86d5ff435fa",
         88_500_985, "Apache-2.0", (None, "nsfw"), side=384, raw_scores=True, centred=True),
)}
FIRST, SECOND = "small", ("large", "independent")


def folder():
    return Path(os.environ.get("FEDERAL_MODELS") or Path.home() / ".federal" / "models")


def digest(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def located(spec, where=None):
    where = Path(where or folder())
    beside = where / f"{spec.name}-{spec.version}.onnx"
    return beside if beside.is_file() else where / f"{spec.name}.onnx"


def install(name, where=None, opener=urllib.request.urlopen):
    spec = SPECS[name]
    path = located(spec, where)
    if path.is_file():
        if digest(path) == spec.sha256:
            return path
        path = path.with_name(f"{name}-{spec.version}.onnx")
    path.parent.mkdir(parents=True, exist_ok=True)
    part, size, seen = path.with_suffix(".part"), 0, hashlib.sha256()
    try:
        with opener(spec.url, timeout=60) as reply, open(part, "wb") as file:
            while chunk := reply.read(1 << 20):
                size += len(chunk)
                if size > spec.size:
                    break
                seen.update(chunk)
                file.write(chunk)
        if size != spec.size or seen.hexdigest() != spec.sha256:
            raise ValueError("The downloaded model isn't the one that was pinned, so it wasn't kept.")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)
    return path


class Model:
    def __init__(self, name, where=None):
        self.spec = SPECS[name]
        self.name, self.version, self.path = name, self.spec.version, located(self.spec, where)
        self.side = self.spec.side
        self.categories = tuple(filter(None, self.spec.classes))
        self.session, self.lock = None, threading.Lock()
        self.refused = None
        self.works = False

    def available(self):
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            return False
        return self.path.is_file()

    def problem(self):
        if not self.works:
            try:
                self.classify(np.zeros((self.side, self.side, 3), np.uint8))
            except ModelUnavailable as problem:
                return str(problem)
        return None

    def load(self):
        with self.lock:
            if self.session is None:
                if not self.available():
                    raise ModelUnavailable(f"The {self.spec.name} model isn't installed. Run: python -m federal install")
                file = self.path.stat()
                file = file.st_size, file.st_mtime_ns
                if self.refused and self.refused[0] == file and time.monotonic() < self.refused[2]:
                    raise ModelUnavailable(self.refused[1])
                try:
                    self.session = self.open()
                except Exception as problem:
                    known = isinstance(problem, ModelUnavailable)
                    why = str(problem) if known else f"The {self.spec.name} model can't be loaded."
                    self.refused = file, why, time.monotonic() + RETRY
                    raise ModelUnavailable(why) from problem
            return self.session

    def open(self):
        if digest(self.path) != self.spec.sha256:
            raise ModelUnavailable(f"The {self.spec.name} model file isn't the one that was pinned.")
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        return onnxruntime.InferenceSession(str(self.path), options, providers=["CPUExecutionProvider"])

    def classify(self, picture):
        self.works, session = False, self.load()
        try:
            pixels = np.asarray(picture, dtype=np.float32).transpose(2, 0, 1)[np.newaxis]
            if self.spec.centred:
                pixels = pixels / 127.5 - 1
            scores = np.asarray(session.run(None, {session.get_inputs()[0].name: pixels})[0][0], dtype=np.float64)
        except Exception as problem:
            raise ModelUnavailable(f"The {self.spec.name} model failed while checking a picture.") from problem
        if self.spec.raw_scores:
            scores = np.exp(scores - scores.max())
            scores /= scores.sum()
        if scores.shape != (len(self.spec.classes),) or not np.isfinite(scores).all() or abs(scores.sum() - 1) > 0.02:
            raise ModelUnavailable(f"The {self.spec.name} model gave an answer that doesn't make sense.")
        self.works = True
        return {category: float(score) for category, score in zip(self.spec.classes, scores, strict=True) if category}
