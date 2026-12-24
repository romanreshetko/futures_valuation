from math import exp, fsum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from .schemas import Direction, Features, Forecast, Instrument, Probabilities

VERSION = "logit-4h-v1"
DIRECTIONS: tuple[Direction, ...] = ("down", "flat", "up")


class LogisticModel(BaseModel):
    numeric: list[str]
    median: list[float]
    mean: list[float]
    scale: list[float]
    slots: list[int]
    weekdays: list[int]
    coefficients: list[list[float]]
    intercept: list[float]
    classes: tuple[Literal[-1], Literal[0], Literal[1]]

    def predict(self, features: Features) -> Forecast:
        values = features.model_dump()
        vector = []
        for name, median, mean, scale in zip(
            self.numeric, self.median, self.mean, self.scale, strict=True
        ):
            value = values[name]
            vector.append(((median if value is None else value) - mean) / scale)

        vector.extend(float(features.slot == slot) for slot in self.slots)
        vector.extend(float(features.weekday == day) for day in self.weekdays)
        logits = [
            bias + fsum(x * w for x, w in zip(vector, weights, strict=True))
            for bias, weights in zip(self.intercept, self.coefficients, strict=True)
        ]
        best = max(range(len(logits)), key=logits.__getitem__)
        weights = [exp(score - logits[best]) for score in logits]
        total = fsum(weights)
        down, flat, up = (weight / total for weight in weights)
        return Forecast(
            instrument=features.instrument,
            direction=DIRECTIONS[best],
            probabilities=Probabilities(down=down, flat=flat, up=up),
            model_version=VERSION,
        )


models = TypeAdapter(dict[Instrument, LogisticModel]).validate_json(
    Path(__file__).with_name("models.json").read_bytes()
)
if set(models) != {"BR", "NG", "GD"}:
    raise ValueError("Неполный набор моделей")
