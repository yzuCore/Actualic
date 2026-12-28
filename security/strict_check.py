import logging
from dataclasses import dataclass

from security.federal import Engine, ModelUnavailable, Thresholds
from security.federal.models import trail

STRICT = "independent"
LOOKS = 3
log = logging.getLogger("federal")


@dataclass(frozen=True)
class StrictThresholds(Thresholds):
    pass


class StrictEngine(Engine):
    def second_look(self, picture, limits, suspects, result):
        model = next((model for model in self.second if model.spec.name == STRICT), None) if len(self.second) > 1 else None
        if isinstance(limits, StrictThresholds) and model and not any(category == "nsfw" for _, _, category, _ in suspects):
            suspects = sorted(suspects + self.strict_look(picture, limits.nsfw, model, result), reverse=True)
        return super().second_look(picture, limits, suspects, result)

    @staticmethod
    def strict_look(picture, level, model, result):
        last, highest, found = len(picture.frames) - 1, 0, []
        for at in sorted({round(last * step / (LOOKS - 1)) for step in range(LOOKS)}):
            try:
                score = model.classify(picture.frames[at].views[model.side])["nsfw"]
            except ModelUnavailable as problem:
                log.warning("The stricter check failed: %s", trail(problem))
                break
            highest = max(highest, score)
            result.second_scores = {"nsfw": round(highest, 4)}
            if score >= level.unsure:
                found.append((score / level.flag, score, "nsfw", at))
        return found
