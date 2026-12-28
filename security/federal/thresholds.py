from dataclasses import dataclass, field

CATEGORIES = ("nsfw", "gore")


@dataclass(frozen=True)
class Level:
    unsure: float
    flag: float
    certain: float

    def __post_init__(self):
        values = (self.unsure, self.flag, self.certain)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            raise ValueError("Thresholds are numbers from 0 to 1.")
        if not 0 < self.unsure <= self.flag <= self.certain <= 1:
            raise ValueError("Thresholds go up from unsure to flag to certain, between 0 and 1.")


@dataclass(frozen=True)
class Thresholds:
    nsfw: Level = field(default=Level(0.50, 0.85, 0.97))
    gore: Level = field(default=Level(0.70, 0.90, 0.98))

    @classmethod
    def read(cls, values):
        if not isinstance(values, dict) or set(values) - set(CATEGORIES):
            raise ValueError(f"Thresholds are set for: {', '.join(CATEGORIES)}.")
        levels = {}
        for category, given in values.items():
            normal = getattr(cls(), category)
            if not isinstance(given, dict) or set(given) - {"unsure", "flag", "certain"}:
                raise ValueError("Each category takes unsure, flag and certain.")
            levels[category] = Level(**{"unsure": normal.unsure, "flag": normal.flag, "certain": normal.certain, **given})
        return cls(**levels)
