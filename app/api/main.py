from time import perf_counter
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from . import service
from .auth import Config, issue_token, require_admin
from .database import Prediction, session
from .model import VERSION, models
from .schemas import (
    Credentials,
    Deleted,
    Error,
    Features,
    Forecast,
    Health,
    Info,
    Record,
    Stats,
    Token,
)

app = FastAPI(
    title="Прогноз движения фьючерсов",
    description="Получите JWT через POST /token и вставьте access_token в Authorize для очистки истории.",
    responses={503: {"model": Error, "description": "База данных недоступна"}},
)
Database = Annotated[Session, Depends(session)]


@app.middleware("http")
async def start_timer(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request.state.started = perf_counter()
    return await call_next(request)


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Ошибка базы данных"})


@app.get("/info", summary="Назначение и версия модели")
def info() -> Info:
    return Info(
        description="Прогноз направления следующей четырёхчасовой свечи того же контракта",
        model="Логистическая регрессия по рыночным и календарным признакам",
        version=VERSION,
        instruments=list(models),
    )


@app.get("/health", summary="Проверка готовности сервиса и таблицы прогнозов")
def health(db: Database) -> Health:
    db.execute(select(Prediction).limit(1))
    return Health()


@app.post("/token", summary="Получить JWT на 30 минут", responses={401: {"model": Error}})
def token(credentials: Credentials, config: Config) -> Token:
    return issue_token(credentials, config)


@app.post("/forward", summary="Получить прогноз и сохранить его в истории")
def forward(features: Features, request: Request, db: Database) -> Forecast:
    """down — снижение, flat — изменение в пределах ±0,25 исторической σ, up — рост."""
    return service.predict(db, features, request.state.started)


@app.get("/history", summary="Последние прогнозы, от новых к старым")
def history(
    db: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Record]:
    query = select(Prediction).order_by(Prediction.id.desc()).limit(limit).offset(offset)
    return [Record.model_validate(row) for row in db.scalars(query)]


@app.get("/stats", summary="Статистика успешных запросов /forward")
def stats(db: Database) -> Stats:
    """Время от начала обработки запроса до вставки прогноза в БД, в миллисекундах."""
    return service.statistics(db)


@app.delete(
    "/history",
    dependencies=[Depends(require_admin)],
    summary="Очистить историю и статистику",
    responses={401: {"model": Error}, 403: {"model": Error}},
)
def clear_history(db: Database) -> Deleted:
    result = db.connection().execute(delete(Prediction))
    db.commit()
    return Deleted(deleted=result.rowcount)
