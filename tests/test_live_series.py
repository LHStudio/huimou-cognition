import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.system import register


def test_live_series_rehydrates_recent_session_points():
    manager = SimpleNamespace(
        _lock=threading.RLock(), active=True, session_id="session-1",
        records=[
            {"t": -1.0, "score": 80, "state": "focused"},
            {"t": 300.0, "score": 50, "state": "normal"},
            {"t": 590.0, "score": 30, "state": "distracted"},
        ],
        snapshot=lambda: {"t": 600.0},
    )
    ctx = SimpleNamespace(
        cfg=SimpleNamespace(), manager=manager, classroom=SimpleNamespace(),
        pipeline=SimpleNamespace(), notifier=SimpleNamespace(), app_state={},
    )
    app = FastAPI()
    app.include_router(register(ctx))

    response = TestClient(app).get("/api/session/live-series?window_s=600")
    assert response.status_code == 200
    payload = response.json()
    assert payload["active"] is True
    assert payload["session_id"] == "session-1"
    assert payload["elapsed"] == 600
    assert payload["points"] == [
        {"t": 300.0, "score": 50.0, "state": "normal"},
        {"t": 590.0, "score": 30.0, "state": "distracted"},
    ]


def test_live_series_uses_last_record_time_after_session_stops():
    manager = SimpleNamespace(
        _lock=threading.RLock(), active=False, session_id=None,
        records=[
            {"t": 100.0, "score": 80, "state": "focused"},
            {"t": 500.0, "score": 55, "state": "normal"},
            {"t": 900.0, "score": 35, "state": "distracted"},
        ],
        snapshot=lambda: {"t": 0.0},
    )
    ctx = SimpleNamespace(
        cfg=SimpleNamespace(), manager=manager, classroom=SimpleNamespace(),
        pipeline=SimpleNamespace(), notifier=SimpleNamespace(), app_state={},
    )
    app = FastAPI()
    app.include_router(register(ctx))

    response = TestClient(app).get("/api/session/live-series?window_s=600")
    assert response.status_code == 200
    payload = response.json()
    assert payload["active"] is False
    assert payload["elapsed"] == 900
    assert [point["t"] for point in payload["points"]] == [500, 900]
