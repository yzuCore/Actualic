import hashlib
import json
import secrets
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from core.paths import RUNTIME
from database.storage import DATABASE, _connection, journal_mode

MODELS = RUNTIME / "models" / "federal"
EARLIER_MODEL = RUNTIME / "models" / "image-safety-classifier-xs.onnx"
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
KEEP_TESTS, MOST_TESTS = 90 * 86_400, 2_000
LABELS = ("safe", "nsfw", "gore")
TESTS = """CREATE TABLE IF NOT EXISTS image_tests(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, sha BLOB NOT NULL, created INTEGER NOT NULL, label TEXT, found TEXT,
    decision TEXT NOT NULL, scores TEXT NOT NULL, models TEXT NOT NULL, UNIQUE(scope, sha))"""
NSFW, GRAPHIC = 0.85, 0.90


class ImageSafetyUnavailable(RuntimeError):
    pass


def models(folder=MODELS):
    from security.federal.models import FIRST, SECOND, Model

    first = Model(FIRST, folder)
    if folder == MODELS and not first.path.is_file():
        first.path = EARLIER_MODEL
    return first, [Model(name, folder) for name in SECOND]


def checker(folder):
    from security.strict_check import StrictEngine

    first, second = models(folder)
    return StrictEngine(first, [model for model in second if model.available()])


def install_models(folder=MODELS):
    from security.federal.models import FIRST, SECOND, install

    return [install(name, folder) for name in (FIRST, *SECOND)]


class Classifier:
    def __init__(self, folder=MODELS, root=RUNTIME):
        self.folder, self.root = Path(folder), Path(root)
        self.engine, self.memory, self.lock = None, None, threading.RLock()

    def available(self):
        try:
            return models(self.folder)[0].available()
        except ImportError:
            return False

    def store(self):
        with self.lock:
            if self.memory is None:
                try:
                    from security.federal import Store

                    with _connection(self.root):
                        pass
                    self.memory = Store(self.root / DATABASE, prefix="federal_", journal=journal_mode())
                except (ImportError, OSError, sqlite3.Error) as error:
                    raise ImageSafetyUnavailable(f"The image check can't open its records: {type(error).__name__}.") from error
            return self.memory

    def start(self):
        with self.lock:
            if self.engine is None:
                if not self.available():
                    raise ImageSafetyUnavailable("The image model isn't installed on this Actualic instance.")
                from security.federal.isolation import IsolatedEngine

                self.engine = IsolatedEngine(self.store(), make=partial(checker, self.folder), workers=1)
            return self.engine

    def scan(self, data, scope=None, nsfw=NSFW, graphic=GRAPHIC, strict=False):
        engine = self.start()
        from security.federal import Level, ModelUnavailable, Thresholds
        from security.federal.isolation import ScanFailed
        from security.strict_check import StrictThresholds

        normal = Thresholds()
        limits = (StrictThresholds if strict else Thresholds)(
            nsfw=Level(normal.nsfw.unsure, nsfw, max(nsfw, normal.nsfw.certain)),
            gore=Level(normal.gore.unsure, graphic, max(graphic, normal.gore.certain)))
        try:
            return engine.scan(data, scope, limits)
        except (ModelUnavailable, ScanFailed) as error:
            raise ImageSafetyUnavailable(str(error)) from None

    def review(self, scope, picture, correct):
        if picture and self.store().review(scope, picture, correct):
            return True
        self.count(scope, **{"confirmed" if correct else "dismissed": 1})
        return False

    def count(self, scope, **changes):
        self.store().count(scope, **changes)

    def stats(self, scope):
        return self.store().stats(scope)

    def test(self, data, scope, nsfw=NSFW, graphic=GRAPHIC):
        result = self.scan(data, None, nsfw, graphic, strict=True)
        found = result.category if concerning(result, nsfw, graphic) else None
        scores = {"first": result.scores, "second": result.second_scores, "by": result.decided_by, "frames": result.frames_checked}
        with self.tests() as db:
            row = db.execute(
                "INSERT INTO image_tests VALUES (?,?,?,?,NULL,?,?,?,?) ON CONFLICT(scope, sha) DO UPDATE SET "
                "created=excluded.created, found=excluded.found, decision=excluded.decision, scores=excluded.scores, "
                "models=excluded.models RETURNING id, label",
                (secrets.token_hex(8), scope, hashlib.sha256(data).digest(), int(time.time()), found, result.decision,
                 json.dumps(scores), json.dumps(result.models))).fetchone()
            db.execute("DELETE FROM image_tests WHERE scope=? AND id NOT IN (SELECT id FROM image_tests WHERE scope=? "
                       "ORDER BY created DESC, rowid DESC LIMIT ?)", (scope, scope, MOST_TESTS))
        return result, *row

    @contextmanager
    def tests(self):
        with _connection(self.root) as db:
            db.execute(TESTS)
            yield db

    def label(self, scope, name, label):
        if label not in LABELS:
            raise ValueError("A picture is safe, nsfw or gore.")
        with self.tests() as db:
            row = db.execute("UPDATE image_tests SET label=? WHERE id=? AND scope=? RETURNING found",
                             (label, name, scope)).fetchone()
        return row and verdict(label, row[0])

    def answers(self, scope):
        with self.tests() as db:
            return dict(Counter(verdict(*row) for row in db.execute(
                "SELECT label, found FROM image_tests WHERE scope=? AND label IS NOT NULL", (scope,))))

    def forget(self, scope):
        with self.tests() as db:
            gone = db.execute("DELETE FROM image_tests WHERE scope=?", (scope,)).rowcount
        return self.store().forget(scope) + gone

    def tidy(self):
        self.store().tidy()
        with self.tests() as db:
            db.execute("DELETE FROM image_tests WHERE created < ?", (int(time.time()) - KEEP_TESTS,))

    def close(self):
        with self.lock:
            if self.engine is not None:
                self.engine.close()
            if self.memory is not None:
                self.memory.close()
            self.engine = self.memory = None


def verdict(label, found):
    if label == "safe":
        return "false alarm" if found else "right"
    return "right" if found else "missed"


def concerning(result, nsfw=NSFW, graphic=GRAPHIC):
    if result.decision not in ("flagged", "review"):
        return False
    return result.confidence is None or result.confidence >= (nsfw if result.category == "nsfw" else graphic)
