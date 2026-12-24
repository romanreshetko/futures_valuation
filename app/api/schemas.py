from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, SecretStr

Instrument = Literal["BR", "NG", "GD"]
Direction = Literal["down", "flat", "up"]
Number = Annotated[FiniteFloat, Field(ge=-1e10, le=1e10)]
PositiveOrZero = Annotated[Number, Field(ge=0)]


class Features(BaseModel):
    """Расширенный набор ML.ipynb. Доходности логарифмические, в долях единицы."""

    model_config = ConfigDict(extra="forbid", strict=True)
    instrument: Instrument
    ret_now: Number = Field(description="Доходность последней закрытой свечи")
    ret_lag_1: Number | None = Field(description="Доходность одну свечу назад")
    ret_lag_3: Number | None = Field(description="Доходность три свечи назад")
    momentum_4: Number | None = Field(description="Сумма последних 4 доходностей")
    momentum_16: Number | None = Field(description="Сумма последних 16 доходностей")
    volatility_20: PositiveOrZero | None = Field(description="Стандартное отклонение за 20 свечей")
    volatility_ratio: PositiveOrZero | None = Field(
        description="Отношение волатильностей за 4 и 20 свечей"
    )
    log_range: PositiveOrZero = Field(description="ln(high / low)")
    relative_volume: Number | None = Field(
        description="Z-оценка ln(1 + объём) по предыдущим 80 свечам"
    )
    slot: Literal[5, 9, 13, 17, 21] = Field(description="Временной слот свечи из bars_4h")
    weekday: int = Field(ge=0, le=6, description="Понедельник — 0")


class Probabilities(BaseModel):
    down: float
    flat: float
    up: float


class Forecast(BaseModel):
    instrument: Instrument
    direction: Direction
    probabilities: Probabilities
    model_version: str


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime
    features: Features
    forecast: Forecast
    elapsed_ms: float


class Stats(BaseModel):
    count: int
    mean_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


class Info(BaseModel):
    description: str
    model: str
    version: str
    instruments: list[Instrument]


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Credentials(BaseModel):
    username: str
    password: SecretStr


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class Deleted(BaseModel):
    deleted: int


class Error(BaseModel):
    detail: str
