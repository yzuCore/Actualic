import hashlib
import logging
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field

from . import pictures
from .models import FIRST, SECOND, Model, ModelUnavailable, trail
from .thresholds import CATEGORIES, Thresholds

SECOND_LOOKS = 3
CLEAR, INCOMPLETE, REVIEW, FLAGGED = "clear", "incomplete", "review", "flagged"
OPERATIONAL, DEGRADED, UNAVAILABLE = "operational", "degraded", "unavailable"
log = logging.getLogger("federal")


@dataclass
class Result:
    decision: str
    category: str = None
    confidence: float = None
    decided_by: str = "first"
    scores: dict = field(default_factory=dict)
    second_scores: dict = None
    frame: int = None
    frames: int = 1
    frames_checked: int = 0
    complete: bool = True
    problems: list = field(default_factory=list)
    models: dict = field(default_factory=dict)
    id: str = None
    ms: float = 0.0

    def as_dict(self):
        return asdict(self)


class Engine:
    missing = ()

    def __init__(self, first=None, second=(), store=None, thresholds=None):
        self.first = first or Model(FIRST)
        self.second = tuple(second)
        self.store = store
        self.thresholds = thresholds or Thresholds()

    @classmethod
    def installed(cls, store=None, thresholds=None, second=SECOND):
        wanted = list(map(Model, second))
        engine = cls(second=[model for model in wanted if model.available()], store=store, thresholds=thresholds)
        engine.missing = tuple(model.name for model in wanted if model not in engine.second)
        return engine

    def available(self):
        return self.first.available()

    def status(self):
        first, *others = (model.problem() for model in (self.first, *self.second))
        problems = [problem for problem in (first, *others) if problem]
        return {"state": UNAVAILABLE if first else DEGRADED if problems else OPERATIONAL,
                "second_models": others.count(None), "problems": problems, "missing": list(self.missing),
                "models": dict(filter(None, map(self.version, (self.first, *self.second))))}

    @staticmethod
    def version(model):
        return (model.name, model.version) if hasattr(model, "version") else None

    def scan(self, data, scope=None, thresholds=None):
        started, saving = time.perf_counter(), self.store is not None and scope is not None
        limits, sha = thresholds or self.thresholds, hashlib.sha256(data).digest()
        same = self.store.match(scope, sha) if saving else None
        about = self.store.about(same[2]) if same else None
        prints, known, hit = b"", same, None
        if about:
            result = Result(CLEAR, frames=about[0], complete=about[1])
        else:
            try:
                with self.opening(data) as (picture, judge):
                    prints = b"".join(frame.print for frame in picture.frames if not frame.extra)
                    if saving and not same:
                        known = self.store.match(scope, sha, prints)
                    result = Result(CLEAR, frames=picture.total, complete=picture.complete)
                    if known is None:
                        result, hit = judge(limits)
                    if hit is not None:
                        prints, hit = self.placed(picture.frames, prints, hit)
            except Exception as problem:
                if saving:
                    self.store.count(scope, **{getattr(problem, "counted_as", "failed"): 1})
                raise
            if same:
                self.store.describe(same[2], result.frames, result.complete)
        if known is not None:
            correct, category, result.id = known
            result.decided_by = "person"
            if correct:
                result.decision, result.category, result.frame = FLAGGED, category, about[2] if about else None
            elif not same and not result.complete:
                result.decision = INCOMPLETE
        if saving and hit is not None:
            result.id = self.store.remember(scope, sha, prints, hit, result.category, frames=result.frames,
                                            complete=result.complete, frame=result.frame, models=result.models)
        result.ms = round((time.perf_counter() - started) * 1000, 1)
        if saving:
            self.count(scope, result)
        return result

    @staticmethod
    def placed(frames, prints, hit):
        if frames[hit].extra:
            return prints + frames[hit].print, len(prints) // pictures.PRINT
        return prints, sum(not frame.extra for frame in frames[:hit])

    def read(self, data):
        return pictures.read(data, {model.side for model in (self.first, *self.second)})

    @contextmanager
    def opening(self, data):
        picture = self.read(data)
        yield picture, lambda limits: self.judge(picture, limits)

    def judge(self, picture, limits):
        best, suspects, result = {}, [], Result(CLEAR, frames=picture.total, complete=picture.complete)
        result.models.update(filter(None, [self.version(self.first)]))
        for at, frame in enumerate(picture.frames):
            scores = self.first.classify(frame.views[self.first.side])
            result.frames_checked += 1
            for category, score in scores.items():
                best[category] = max(best.get(category, 0), score)
                level = getattr(limits, category)
                if score >= level.unsure:
                    suspects.append((score / level.flag, score, category, at))
            result.scores = {category: round(score, 4) for category, score in best.items()}
            certain = [(score, category) for category, score in scores.items() if score >= getattr(limits, category).certain]
            if certain:
                score, category = max(certain)
                return self.decide(result, FLAGGED, category, score, frame), at
        suspects.sort(reverse=True)
        return self.second_look(picture, limits, suspects, result)

    def second_look(self, picture, limits, suspects, result):
        doubt, looks, cleared = None, 0, []
        for _, score, category, at in suspects:
            level, frame = getattr(limits, category), picture.frames[at]
            able = [model for model in self.second if category in model.categories]
            if not able:
                if score >= level.flag:
                    return self.decide(result, FLAGGED, category, score, frame), at
                continue
            alike = [other.tiny for what, other in cleared if what == category]
            if alike and pictures.differences(frame.tiny, alike).min() <= pictures.SAME:
                continue
            looks += 1
            again, surest = self.second_opinion(frame, category, able, result) if looks <= SECOND_LOOKS else (None, 0)
            if again is None:
                doubt = doubt or (category, score, frame, at, "first")
                continue
            before = result.second_scores or {}
            result.second_scores = before | {name: max(round(value, 4), before.get(name, 0)) for name, value in again.items()}
            if again[category] >= level.flag:
                result.decided_by = "second"
                return self.decide(result, FLAGGED, category, again[category], frame), at
            if again[category] >= level.unsure or surest >= level.flag:
                doubt = doubt or (category, max(score, surest), frame, at, "second")
            else:
                cleared.append((category, frame))
        if doubt:
            category, score, frame, at, result.decided_by = doubt
            return self.decide(result, REVIEW, category, score, frame), at
        if result.second_scores is not None:
            result.decided_by = "second"
        if not result.complete:
            result.decision = INCOMPLETE
        return result, None

    def second_opinion(self, frame, category, able, result):
        answers = []
        for model in able:
            try:
                answers.append(model.classify(frame.views[model.side]))
            except ModelUnavailable as problem:
                log.warning("A second opinion failed: %s", trail(problem))
                if str(problem) not in result.problems:
                    result.problems.append(str(problem))
            else:
                result.models.update(filter(None, [self.version(model)]))
        if not answers:
            return None, 0
        found = {name: [answer[name] for answer in answers if name in answer] for name in CATEGORIES}
        return {name: sum(scores) / len(scores) for name, scores in found.items() if scores}, max(found[category])

    @staticmethod
    def decide(result, decision, category, score, frame):
        result.decision, result.category, result.confidence, result.frame = decision, category, round(score, 4), frame.index
        return result

    def count(self, scope, result):
        changes = {"scanned": 1, "ms": result.ms, "frames": result.frames_checked}
        if result.category:
            changes |= {result.decision: 1, f"{result.decision}_{result.category}": 1}
        if result.decided_by == "person":
            changes["repeats"] = 1
        if result.second_scores is not None:
            changes["second_looks"] = 1
            if result.decision == CLEAR:
                changes["second_cleared"] = 1
        if not result.complete:
            changes["incomplete"] = 1
        if result.problems:
            changes["second_failed"] = 1
        self.store.count(scope, **changes)

    def review(self, scope, name, correct):
        if self.store is None:
            raise RuntimeError("Reviews need a store.")
        return self.store.review(scope, name, correct)


__all__ = ["CATEGORIES", "CLEAR", "DEGRADED", "FLAGGED", "INCOMPLETE", "OPERATIONAL", "REVIEW", "UNAVAILABLE", "Engine", "Result"]
