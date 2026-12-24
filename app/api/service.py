from statistics import mean, quantiles
from time import perf_counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import Prediction
from .model import models
from .schemas import Features, Forecast, Stats


def predict(db: Session, features: Features, started: float) -> Forecast:
    forecast = models[features.instrument].predict(features)
    record = Prediction(
        features=features.model_dump(), forecast=forecast.model_dump(), elapsed_ms=0.0
    )
    db.add(record)
    db.flush()
    record.elapsed_ms = (perf_counter() - started) * 1000
    db.commit()
    return forecast


def statistics(db: Session) -> Stats:
    times = db.scalars(select(Prediction.elapsed_ms)).all()
    if not times:
        return Stats(count=0, mean_ms=None, p50_ms=None, p95_ms=None, p99_ms=None)
    percentiles = quantiles(times, n=100, method="inclusive") if len(times) > 1 else [times[0]] * 99
    return Stats(
        count=len(times),
        mean_ms=mean(times),
        p50_ms=percentiles[49],
        p95_ms=percentiles[94],
        p99_ms=percentiles[98],
    )
