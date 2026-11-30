# -*- coding: utf-8 -*-
"""Резерв основной LLM: облако недоступно → локальная llama.

Проверяем, что резерв включается только на временных сбоях и что
thought_signature Gemini не теряется при возврате результата инструмента.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import AppConfig  # noqa: E402
from core.qwen_provider import QwenProvider  # noqa: E402
from openai import APIConnectionError, BadRequestError  # noqa: E402


class FakeCompletions:
    """Подменный `client.chat.completions`: ответы по очереди или ошибка."""

    def __init__(self, *, error=None, contents=None) -> None:
        self.error = error
        self.contents = list(contents or ["ок"])
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        content = self.contents.pop(0) if self.contents else "ок"
        if isinstance(content, Exception):
            raise content
        if isinstance(content, str):
            message = SimpleNamespace(content=content, tool_calls=None)
        else:
            message = content
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeClient:
    def __init__(self, **kwargs) -> None:
        self.chat = SimpleNamespace(completions=FakeCompletions(**kwargs))


def _config(**overrides) -> AppConfig:
    values = dict(
        llm_provider="openai_compat",
        qwen_api_key="test-key",
        qwen_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model="gemini-3.5-flash-lite",
        timeout=20,
        fallback_enabled=True,
    )
    values.update(overrides)
    return AppConfig(**values)


def _connection_error() -> APIConnectionError:
    return APIConnectionError(request=httpx.Request("POST", "http://test"))


def test_complete_falls_back_on_connection_error() -> None:
    provider = QwenProvider(_config())
    provider._client = FakeClient(error=_connection_error())
    provider._fallback = FakeClient(contents=["локальный ответ"])

    answer = provider.complete([{"role": "user", "content": "Привет"}])

    assert answer == "локальный ответ"
    assert provider._fallback.chat.completions.calls[0]["model"] == "gemini-3.5-flash-lite"


def test_complete_does_not_hide_config_errors() -> None:
    provider = QwenProvider(_config())
    provider._client = FakeClient(error=ValueError("неверный ключ"))
    provider._fallback = FakeClient(contents=["локальный ответ"])

    with pytest.raises(ValueError):
        provider.complete([{"role": "user", "content": "Привет"}])
    assert provider._fallback.chat.completions.calls == []


@pytest.mark.parametrize("message,allowed", [
    ("User location is not supported for the API use.", True),
    ("Invalid tool arguments", False),
])
def test_location_restriction_uses_enabled_local_fallback(message, allowed):
    error = BadRequestError(message, response=httpx.Response(400, request=httpx.Request("POST", "https://test")), body={})
    provider = QwenProvider(_config())
    provider._client = FakeClient(error=error)
    provider._fallback = FakeClient(contents=["локальный ответ"])
    if allowed:
        assert provider.complete([{"role": "user", "content": "Привет"}]) == "локальный ответ"
    else:
        with pytest.raises(BadRequestError):
            provider.complete([{"role": "user", "content": "Привет"}])
        assert not provider._fallback.chat.completions.calls
def test_fallback_disabled_by_default() -> None:
    provider = QwenProvider(_config(fallback_enabled=False))
    assert not provider._fallback_available()

    provider = QwenProvider(_config(qwen_base_url="http://127.0.0.1:8080/v1"))
    assert not provider._fallback_available()  # основная уже локальная


def test_fallback_failure_keeps_original_error() -> None:
    provider = QwenProvider(_config())
    provider._client = FakeClient(error=_connection_error())
    provider._fallback = FakeClient(error=RuntimeError("llama не запущена"))

    with pytest.raises(APIConnectionError):
        provider.complete([{"role": "user", "content": "Привет"}])


def test_no_fallback_after_tool_side_effect() -> None:
    """Инструмент уже сработал — повтор на резервной модели небезопасен."""
    tool_call = SimpleNamespace(
        id="call_1",
        type="function",
        function=SimpleNamespace(
            name="delete_path", arguments='{"path": "C:/tmp/x"}',
        ),
        extra_content=None,
    )
    tool_message = SimpleNamespace(content="", tool_calls=[tool_call])

    provider = QwenProvider(_config())
    provider._client = FakeClient(contents=[tool_message, _connection_error()])
    provider._fallback = FakeClient(contents=["локальный ответ"])
    executed: list[tuple[str, dict]] = []

    with pytest.raises(APIConnectionError):
        provider.complete_with_tools(
            [{"role": "user", "content": "Удали файл"}],
            execute_tool=lambda name, args: (
                executed.append((name, args)) or {"ok": True}
            ),
            finalize_without_tools=lambda _messages: "готово",
            functions=[],
        )

    assert executed == [("delete_path", {"path": "C:/tmp/x"})]
    assert provider._fallback.chat.completions.calls == []


def test_tool_call_keeps_thought_signature() -> None:
    tool_call = SimpleNamespace(
        id="call_1",
        type="function",
        function=SimpleNamespace(
            name="open_url", arguments='{"url": "https://youtube.com"}',
        ),
        extra_content={"google": {"thought_signature": "sig-123"}},
    )
    tool_message = SimpleNamespace(content="", tool_calls=[tool_call])

    provider = QwenProvider(_config())
    provider._client = FakeClient(contents=[tool_message, "YouTube открыт."])
    executed: list[tuple[str, dict]] = []

    answer = provider.complete_with_tools(
        [{"role": "user", "content": "Открой YouTube"}],
        execute_tool=lambda name, args: (
            executed.append((name, args)) or {"ok": True, "message": "открыто"}
        ),
        finalize_without_tools=lambda _messages: "готово",
        functions=[],
    )

    assert answer == "YouTube открыт."
    assert executed == [("open_url", {"url": "https://youtube.com"})]
    # второй запрос обязан вернуть thought_signature, иначе Gemini отдаёт 400
    second_messages = provider._client.chat.completions.calls[1]["messages"]
    assistant_entry = next(m for m in second_messages if m.get("tool_calls"))
    assert assistant_entry["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": "sig-123"}
    }
