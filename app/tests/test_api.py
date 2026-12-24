from collections.abc import Iterator
from pathlib import Path
from secrets import token_hex

import jwt
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from api.config import settings
from api.database import engine
from api.main import app

# Первая тестовая свеча BR из ML.ipynb.
SAMPLE = {
    "instrument": "BR",
    "ret_now": -0.0284655240008993,
    "ret_lag_1": None,
    "ret_lag_3": -0.006752930726865003,
    "momentum_4": None,
    "momentum_16": None,
    "volatility_20": 0.01965893480833321,
    "volatility_ratio": None,
    "log_range": 0.03529564120953928,
    "relative_volume": 0.33299486307506404,
    "slot": 13,
    "weekday": 4,
}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("JWT_SECRET", token_hex(32))
    monkeypatch.setenv("ADMIN_PASSWORD", token_hex(16))
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    settings.cache_clear()
    engine.cache_clear()
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    with TestClient(app) as test_client:
        yield test_client
    engine().dispose()
    engine.cache_clear()
    command.downgrade(config, "base")
    settings.cache_clear()


def test_info(client: TestClient) -> None:
    assert client.get("/info").json()["instruments"] == ["BR", "NG", "GD"]
    assert client.get("/health").status_code == 200
    schema = client.get("/openapi.json").json()
    assert schema["paths"]["/history"]["delete"]["security"]


def test_validation(client: TestClient) -> None:
    for payload in [
        {},
        {**SAMPLE, "slot": 4},
        {**SAMPLE, "instrument": "XX"},
        {**SAMPLE, "log_range": -1},
    ]:
        assert client.post("/forward", json=payload).status_code == 422
    assert client.get("/stats").json()["count"] == 0


def test_auth(client: TestClient) -> None:
    assert client.post("/token", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.delete("/history").status_code == 401
    secret = settings().jwt_secret.get_secret_value()
    expired = jwt.encode({"sub": "admin", "exp": 1}, secret, algorithm="HS256")
    guest = jwt.encode({"sub": "guest", "exp": 4102444800}, secret, algorithm="HS256")
    for token, status in [("broken", 401), (expired, 401), (guest, 403)]:
        response = client.delete("/history", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == status


def test_prediction_history_and_cleanup(client: TestClient) -> None:
    response = client.post("/forward", json=SAMPLE)
    assert response.status_code == 200
    assert response.json()["direction"] == "up"
    assert response.json()["probabilities"] == pytest.approx(
        {"down": 0.36090051, "flat": 0.20731181, "up": 0.43178768}
    )
    assert client.get("/stats").json()["p50_ms"] > 0
    for instrument in ("GD", "NG"):
        assert client.post("/forward", json={**SAMPLE, "instrument": instrument}).status_code == 200
    record = client.get("/history?offset=2&limit=1").json()[0]
    assert record["forecast"] == response.json()
    assert record["features"] == SAMPLE
    stats = client.get("/stats").json()
    assert stats["count"] == 3
    assert 0 < stats["p50_ms"] <= stats["p95_ms"] <= stats["p99_ms"]

    credentials = {"username": "admin", "password": settings().admin_password.get_secret_value()}
    token = client.post("/token", json=credentials).json()["access_token"]
    deleted = client.delete("/history", headers={"Authorization": f"Bearer {token}"})
    assert deleted.json() == {"deleted": 3}
    assert client.get("/history").json() == []
    assert client.get("/stats").json()["p95_ms"] is None
