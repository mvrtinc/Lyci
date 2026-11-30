# -*- coding: utf-8 -*-
"""Тесты тонкого API-слоя Lyci.

Проверяется контракт между Desktop UI и backend-ом: авторизация по токену,
dev-origin, чат, сессии, настройки, WebSocket и вшивание токена в SPA.
Бизнес-логика не дублируется — сервис подменяется заглушкой.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app import create_app  # noqa: E402
from api.events import EventHub  # noqa: E402
from api.errors import BackendNotReady  # noqa: E402

TOKEN = "test-token"


class FakeService:
    def __init__(self, dev_mode: bool = True) -> None:
        self.token = TOKEN
        self.dev_mode = dev_mode
        self.events = EventHub()
        self.updated_model = None

    async def health(self) -> dict:
        return {"ok": True, "version": "2.0", "assistant": "Lyci"}

    async def run_turn(self, text: str) -> dict:
        return {"turn_id": 1, "reply": f"эхо: {text}", "duration_ms": 1}

    def history(self, limit: int) -> list[dict]:
        return [{"role": "assistant", "text": "история"}][:limit]

    def new_dialogue(self) -> dict:
        return {"ok": True}

    def rate(self, rating: int) -> dict:
        return {"ok": True, "rating": rating}

    def sessions(self) -> list[dict]:
        return [{"id": "2026-11-14", "date": "2026-11-14", "messages": 2, "preview": "привет"}]

    def session_messages(self, session_id: str) -> dict:
        return {"id": session_id, "date": session_id, "messages": []}

    def settings_payload(self) -> dict:
        return {
            "model": {"llm_provider": "openai_compat", "model": "test", "qwen_api_key_set": True},
            "voice": {"tts_engine": "edge"},
            "search": {"web_tools_enabled": True, "chain": ["bing"]},
            "general": {"realtime_enabled": False},
            "catalog": {"providers": {}, "models": {}, "tts_engines": {}},
        }

    def update_model(self, payload) -> dict:
        self.updated_model = payload.model_dump()
        return {"llm_provider": payload.llm_provider or "openai_compat"}

    async def update_general(self, payload) -> dict:
        return {"realtime_enabled": bool(payload.realtime_enabled)}

    def test_voice(self, text: str) -> dict:
        return {"ok": True, "text": text}

    def stop_speech(self) -> None:
        return None


def build(dev_mode: bool = True, ui_dist: Path | None = None) -> TestClient:
    return TestClient(create_app(FakeService(dev_mode), ui_dist=ui_dist))


def test_action_history_requires_authentication_and_valid_uuid():
    from uuid import uuid4

    class Service(FakeService):
        async def action_trace(self, identifier):
            return {'action_id': identifier}

    with TestClient(create_app(Service())) as client:
        identifier = str(uuid4())
        path = f'/api/automation/actions/{identifier}/trace'
        assert client.get(path).status_code == 401
        assert client.get('/api/automation/actions/not-a-uuid/trace', headers={'X-Lyci-Token': TOKEN}).status_code == 422
        assert client.get(path, headers={'X-Lyci-Token': TOKEN}).json() == {'action_id': identifier}


def auth() -> dict[str, str]:
    return {"X-Lyci-Token": TOKEN}


def test_health_is_public() -> None:
    client = build()
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["assistant"] == "Lyci"


def test_state_snapshot_is_protected():
    client = build(dev_mode=False)
    assert client.get("/api/state").status_code == 401
    response = client.get("/api/state", headers=auth())
    assert response.status_code == 200
    assert response.json()["cursor"] == 0
    assert response.json()["session_id"]
    assert response.json()["messages"] == []


def test_expected_startup_unavailability_is_not_an_internal_error(caplog):
    service = FakeService()

    async def starting():
        raise BackendNotReady()

    service.health = starting
    response = TestClient(create_app(service)).get("/api/health")
    assert response.status_code == 503
    assert response.json()["code"] == "backend_not_ready"
    assert response.headers["retry-after"] == "2"
    assert "error_id" not in response.json()
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


@pytest.mark.parametrize("query", ["after=-1&session_id=x", "after=abc&session_id=x", "after=0"])
def test_websocket_rejects_invalid_cursor(query):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as error:
        with build().websocket_connect(f"/ws?token={TOKEN}&{query}"):
            pass
    assert error.value.code == 4400


def test_shutdown_requires_token():
    service = FakeService(dev_mode=False)
    calls = []
    service.request_shutdown = lambda: calls.append(True) or {"ok": True}
    client = TestClient(create_app(service))
    assert client.post("/api/shutdown").status_code == 401
    assert not calls
    assert client.post("/api/shutdown", headers=auth()).json() == {"ok": True}
    assert calls == [True]


def test_protected_route_requires_token() -> None:
    client = build()
    assert client.get("/api/sessions").status_code == 401
    allowed = client.get("/api/sessions", headers=auth())
    assert allowed.status_code == 200
    assert allowed.json()["items"][0]["preview"] == "привет"


def test_dev_origin_allowed_only_in_dev() -> None:
    headers = {"Origin": "http://localhost:1420"}
    assert build(dev_mode=True).get("/api/sessions", headers=headers).status_code == 200
    assert build(dev_mode=False).get("/api/sessions", headers=headers).status_code == 401


def test_chat_turn_returns_reply() -> None:
    client = build()
    response = client.post("/api/chat/turn", json={"text": "привет"}, headers=auth())
    assert response.status_code == 200
    assert response.json() == {"turn_id": 1, "reply": "эхо: привет", "duration_ms": 1}


def test_chat_turn_rejects_empty_text() -> None:
    client = build()
    response = client.post("/api/chat/turn", json={"text": ""}, headers=auth())
    assert response.status_code == 422


def test_model_settings_are_applied() -> None:
    client = build()
    response = client.put(
        "/api/settings/model",
        json={"llm_provider": "qwen", "temperature": 0.7},
        headers=auth(),
    )
    assert response.status_code == 200
    assert response.json()["llm_provider"] == "qwen"


def test_session_detail_uses_real_id() -> None:
    client = build()
    response = client.get("/api/sessions/2026-11-14", headers=auth())
    assert response.status_code == 200
    assert response.json()["id"] == "2026-11-14"


def test_websocket_hello_and_auth() -> None:
    client = build()
    for _ in range(50):
        with client.websocket_connect(f"/ws?token={TOKEN}") as socket:
            hello = socket.receive_json()
            assert hello["type"] == "hello"
            assert hello["data"]["assistant"] == "Lyci"


def test_websocket_rejects_unknown_token() -> None:
    client = build(dev_mode=False)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws?token=wrong") as socket:
            socket.receive_json()


def test_spa_index_gets_runtime_token(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(
        "<html><head><title>Lyci</title></head><body></body></html>",
        encoding="utf-8",
    )
    client = build(ui_dist=tmp_path)
    page = client.get("/")
    assert page.status_code == 200
    assert TOKEN in page.text
    assert "window.__LYCI_TOKEN__" in page.text
    # SPA-маршруты отдают тот же index, а не 404.
    assert client.get("/#/chat").status_code == 200


@pytest.mark.parametrize("http_error", [False, True])
def test_server_errors_hide_details_and_log_redacted_traceback(caplog, http_error):
    class FailingService(FakeService):
        async def run_turn(self, text):
            detail = "postgresql://dbuser:private-db-value@localhost/db password=private-pass-value"
            if http_error:
                raise HTTPException(status_code=503, detail=detail)
            raise RuntimeError(detail)

    client = TestClient(create_app(FailingService()), raise_server_exceptions=False)
    response = client.post("/api/chat/turn", json={"text": "привет"}, headers=auth())

    assert response.status_code == (503 if http_error else 500)
    body = response.json()
    assert body["code"] == "internal_error"
    assert len(body["error_id"]) == 32
    assert body["error_id"] in caplog.text
    assert "[REDACTED]" in caplog.text
    for secret in ("private-db-value", "private-pass-value"):
        assert secret not in response.text
        assert secret not in caplog.text
