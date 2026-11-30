"""Тесты фолбэка LLM: облако упало → отвечает локальная модель.

Проверяем не только «сбой → резерв», но и «залипание» (чтобы не ждать
таймаут на каждой реплике) и фолбэк JSON-режима на 400.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.config import LLMConfig  # noqa: E402
from assistant.llm.client import LLMClient  # noqa: E402
from assistant.llm.failover import FailoverChat  # noqa: E402


def _http_error(status: int) -> RuntimeError:
    """Ошибка в том виде, в каком её отдаёт LLMClient после ретраев."""
    request = httpx.Request("POST", "http://test/v1/chat/completions")
    response = httpx.Response(
        status, request=request,
        json={"error": {"code": status, "message": "high demand"}},
    )
    inner = httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=response,
    )
    error = RuntimeError("LLM недоступна после 2 попыток")
    error.__cause__ = inner
    return error


class FakeChat:
    """Подменный chat-клиент: ответ, ошибка, счётчики вызовов."""
    def __init__(
        self,
        *,
        reply: str = "ok",
        error: Exception | None = None,
        json_reply: Any = None,
    ) -> None:
        self.reply = reply
        self.error = error
        self.json_reply = json_reply if json_reply is not None else {"ok": True}
        self.chat_calls = 0
        self.json_calls = 0
        self.closed = 0

    async def chat(self, system: str, user: str, **kw: Any) -> str:
        self.chat_calls += 1
        if self.error:
            raise self.error
        return self.reply

    async def chat_json(self, system: str, user: str, **kw: Any) -> Any:
        self.json_calls += 1
        if self.error:
            raise self.error
        return self.json_reply

    async def aclose(self) -> None:
        self.closed += 1


@pytest.mark.asyncio
async def test_primary_ok_no_fallback():
    primary, fallback = FakeChat(reply="cloud"), FakeChat(reply="local")
    chat = FailoverChat(primary, fallback)
    assert await chat.chat("s", "u") == "cloud"
    assert primary.chat_calls == 1
    assert fallback.chat_calls == 0


@pytest.mark.asyncio
async def test_primary_error_falls_back():
    primary = FakeChat(error=RuntimeError("нет сети"))
    fallback = FakeChat(reply="local")
    chat = FailoverChat(primary, fallback)
    assert await chat.chat("s", "u") == "local"
    assert fallback.chat_calls == 1


@pytest.mark.asyncio
async def test_chat_json_falls_back():
    primary = FakeChat(error=httpx.ConnectError("boom"))
    fallback = FakeChat(json_reply={"mode": "answer"})
    chat = FailoverChat(primary, fallback)
    assert await chat.chat_json("s", "u") == {"mode": "answer"}
    assert fallback.json_calls == 1


@pytest.mark.asyncio
async def test_sticky_skips_broken_primary():
    primary = FakeChat(error=RuntimeError("down"))
    fallback = FakeChat(reply="local")
    chat = FailoverChat(primary, fallback, cooldown_s=60, trip_after=2)
    for _ in range(3):
        assert await chat.chat("s", "u") == "local"
    # после двух сбоев третья реплика идёт сразу в резерв
    assert primary.chat_calls == 2
    assert fallback.chat_calls == 3


@pytest.mark.asyncio
async def test_success_resets_failure_streak():
    class Flaky(FakeChat):
        def __init__(self) -> None:
            super().__init__(reply="cloud")
            self.fail_next = 1

        async def chat(self, system: str, user: str, **kw: Any) -> str:
            self.chat_calls += 1
            if self.fail_next:
                self.fail_next -= 1
                raise RuntimeError("разовый сбой")
            return self.reply

    primary, fallback = Flaky(), FakeChat(reply="local")
    chat = FailoverChat(primary, fallback, trip_after=2)
    assert await chat.chat("s", "u") == "local"   # сбой → резерв
    assert await chat.chat("s", "u") == "cloud"   # основная восстановилась
    assert primary.chat_calls == 2


@pytest.mark.asyncio
async def test_transient_503_does_not_stick() -> None:
    """503/429 — перегрузка Google, а не «модель умерла»: не залипаем в резерве."""
    primary = FakeChat(error=_http_error(503))
    fallback = FakeChat(reply="local")
    chat = FailoverChat(primary, fallback, cooldown_s=60, trip_after=2)
    for _ in range(3):
        assert await chat.chat("s", "u") == "local"
    # каждая реплика снова пробует основную модель
    assert primary.chat_calls == 3
    assert fallback.chat_calls == 3


@pytest.mark.asyncio
async def test_aclose_closes_both():
    primary, fallback = FakeChat(), FakeChat()
    chat = FailoverChat(primary, fallback)
    await chat.aclose()
    assert primary.closed == 1
    assert fallback.closed == 1


@pytest.mark.asyncio
async def test_json_mode_falls_back_on_400():
    """Endpoint отверг response_format → повтор без него, без серии ретраев."""
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        if "response_format" in payload:
            return httpx.Response(
                400, json={"error": {"message": "response_format unsupported"}},
            )
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"mode": "answer"}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        })

    cfg = LLMConfig(
        base_url="http://test/v1", api_key_env="", model="m",
        max_retries=3, timeout_s=5,
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = LLMClient(cfg, client=http)
    try:
        assert await client.chat_json("s", "u") == {"mode": "answer"}
        # 400 не ретраится: ровно две попытки — с json_mode и без
        assert len(calls) == 2
        assert "response_format" in calls[0]
        assert "response_format" not in calls[1]

        # второй вызов уже не пробует response_format
        assert await client.chat_json("s", "u") == {"mode": "answer"}
        assert len(calls) == 3
        assert "response_format" not in calls[2]
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_json_mode_400_with_other_reason_is_not_retried():
    """400 «User location is not supported» — не про JSON: повтор бессмысленен."""
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(400, json={
            "error": {
                "code": 400,
                "message": "User location is not supported for the API use.",
                "status": "FAILED_PRECONDITION",
            },
        })

    cfg = LLMConfig(
        base_url="http://test/v1", api_key_env="", model="m",
        max_retries=3, timeout_s=5,
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = LLMClient(cfg, client=http)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.chat_json("s", "u")
        assert len(calls) == 1  # один запрос, без повтора «вдруг поможет»
    finally:
        await http.aclose()
