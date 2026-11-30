"""Регрессии ошибок сервиса и однократных файловых подтверждений."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import service as service_module
from api.errors import PUBLIC_ERROR
from api.service import ApiService
from config import AppConfig


class RecordingEvents:
    subscribers = 0

    def __init__(self):
        self.items = []
        self.requests = Queue()

    def publish(self, kind, data):
        self.items.append((kind, data))
        if kind == "confirm.request":
            self.requests.put(data)


def make_service(assistant=None):
    return ApiService(AppConfig(), assistant, RecordingEvents(), token="runtime-secret-for-test")


@pytest.mark.asyncio
async def test_chat_errors_hide_runtime_token_in_http_ws_and_logs(caplog):
    def fail(text):
        raise RuntimeError("runtime-secret-for-test")

    service = make_service(SimpleNamespace(process_text=fail))
    with pytest.raises(service_module.HTTPException) as caught:
        await service.run_turn("привет")
    assert caught.value.detail == PUBLIC_ERROR
    event = next(data for kind, data in service.events.items if kind == "chat.error")
    assert event["code"] == "turn_failed"
    assert event["error_id"] in caplog.text
    assert "runtime-secret-for-test" not in repr(event)
    assert "runtime-secret-for-test" not in caplog.text


@pytest.mark.asyncio
async def test_health_hides_bridge_error():
    service = make_service(SimpleNamespace(proactive=SimpleNamespace(
        enabled=False, error="password=database-secret",
    )))
    result = await service.health()
    assert result["database"]["error"] == PUBLIC_ERROR
    assert result["proactive"]["error"] == PUBLIC_ERROR


@pytest.mark.asyncio
async def test_model_failure_returns_safe_code(caplog):
    def fail():
        raise RuntimeError("api_key=model-secret-value")

    service = make_service(SimpleNamespace(llm=SimpleNamespace(fetch_models=fail)))
    result = await service.test_model()
    assert result["ok"] is False
    assert result["error"] == PUBLIC_ERROR
    assert result["code"] == "model_test_failed"
    assert "model-secret-value" not in repr(result) + caplog.text


@pytest.mark.parametrize("approved", [False, True])
def test_confirmation_is_consumed_once(approved):
    service = make_service()
    with ThreadPoolExecutor() as executor:
        future = executor.submit(service.confirm, "write", "example.txt", "content")
        request = service.events.requests.get(timeout=3)
        try:
            assert service.resolve_confirm(request["id"], approved)
            assert not service.resolve_confirm(request["id"], not approved)
            assert future.result(timeout=3) is approved
        finally:
            if not future.done():
                service.approvals.discard(request["id"])
    assert not service.approvals._pending


def test_expired_confirmation_cannot_be_accepted(monkeypatch):
    service = make_service()
    clock = [10.0]
    monkeypatch.setattr(service_module.time, "monotonic", lambda: clock[0])
    with ThreadPoolExecutor() as executor:
        future = executor.submit(service.confirm, "write", "example.txt", "content")
        request = service.events.requests.get(timeout=3)
        try:
            clock[0] += service_module.CONFIRM_TIMEOUT_S
            assert not service.resolve_confirm(request["id"], True)
        finally:
            if not future.done():
                service.approvals.discard(request["id"])
        assert future.result(timeout=3) is False


def test_confirmation_timeout_cleans_state(monkeypatch):
    monkeypatch.setattr(service_module, "CONFIRM_TIMEOUT_S", 0.001)
    service = make_service()
    assert not service.confirm("write", "example.txt", "content")
    request = service.events.requests.get_nowait()
    assert not service.resolve_confirm(request["id"], True)
    assert not service.approvals._pending


@pytest.mark.asyncio
@pytest.mark.parametrize("status,ok", [
    ("approved", True), ("rejected", True), ("expired", False), (None, False),
])
async def test_hitl_events_report_actual_outcome(status, ok):
    result = {"ok": ok, "status": status}
    bridge = SimpleNamespace(resolve_hitl=lambda request_id, approved: result)
    service = make_service(SimpleNamespace(proactive=bridge))
    assert await service.resolve_hitl(42, True) == result
    events = [data for kind, data in service.events.items if kind == "hitl.resolved"]
    if status is None:
        assert not events
    else:
        assert events[0]["approved"] is (status == "approved")
        assert events[0]["status"] == status
