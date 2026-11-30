# -*- coding: utf-8 -*-
"""Загрузка локальной модели эмбеддингов: сначала кэш, сеть — только при нужде.

Регрессия: sentence-transformers каждый раз ходил в Hugging Face, а httpx
внутри huggingface_hub читал системный SOCKS-прокси из реестра Windows и
падал с «Unknown scheme for proxy URL».
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.config import LLMConfig  # noqa: E402
from assistant.llm.local_embedding import LocalEmbedding  # noqa: E402


def test_load_model_prefers_local_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []

    def factory(name: str, **kwargs):
        calls.append((name, kwargs))
        return "model"

    embedding = LocalEmbedding(LLMConfig(model="m"))
    monkeypatch.setattr(embedding, "_local_snapshot", lambda: "/cache/model")
    assert embedding._load_model(factory) == "model"
    # Готовый путь, а не repo-id: никаких сетевых запросов за конфигом.
    assert calls == [("/cache/model", {"device": "cpu", "local_files_only": True})]


def test_load_model_downloads_when_cache_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []

    def factory(name: str, **kwargs):
        calls.append((name, kwargs))
        return "downloaded"

    embedding = LocalEmbedding(LLMConfig(model="m"))
    monkeypatch.setattr(embedding, "_local_snapshot", lambda: None)
    assert embedding._load_model(factory) == "downloaded"
    assert [name for name, _ in calls] == ["m"]
    assert calls[0][1].get("local_files_only") is None


def test_load_model_falls_back_to_network_on_broken_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Неполный кэш не должен мешать старту: пробуем скачать модель."""
    calls: list[tuple[str, dict]] = []

    def factory(name: str, **kwargs):
        calls.append((name, kwargs))
        if kwargs.get("local_files_only"):
            raise OSError("битый кэш")
        return "downloaded"

    embedding = LocalEmbedding(LLMConfig(model="m"))
    monkeypatch.setattr(embedding, "_local_snapshot", lambda: "/cache/model")
    assert embedding._load_model(factory) == "downloaded"
    assert calls[0] == ("/cache/model", {"device": "cpu", "local_files_only": True})
    assert calls[1][0] == "m"
    assert "local_files_only" not in calls[1][1]


@pytest.mark.asyncio
async def test_get_model_loads_in_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Импорт torch и загрузка модели не должны исполняться в event loop."""
    import threading

    embedding = LocalEmbedding(LLMConfig(model="m"))
    seen: dict[str, object] = {}

    def fake_load() -> str:
        seen["thread"] = threading.current_thread()
        return "model"

    monkeypatch.setattr(embedding, "_load_model", fake_load)
    assert await embedding._get_model() == "model"
    assert seen["thread"] is not threading.main_thread()


def test_local_snapshot_tries_org_prefix_for_short_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Старый конфиг с коротким именем: модель в кэше под sentence-transformers/."""
    import huggingface_hub

    calls: list[str] = []

    def fake_snapshot(model: str, **kwargs: object) -> str:
        calls.append(model)
        if model.startswith("sentence-transformers/"):
            return "/cache/model"
        raise OSError("нет в кэше")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot)
    embedding = LocalEmbedding(LLMConfig(model="paraphrase-multilingual-MiniLM-L12-v2"))
    assert embedding._local_snapshot() == "/cache/model"
    assert calls == [
        "paraphrase-multilingual-MiniLM-L12-v2",
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    ]


@pytest.mark.asyncio
async def test_warmup_does_not_raise_without_model() -> None:
    """Без эмбеддингов Люси обязана запуститься: warmup глушит ошибку."""
    embedding = LocalEmbedding(LLMConfig(model="m"))

    async def broken() -> None:
        raise RuntimeError("нет модели")

    embedding._get_model = broken  # type: ignore[method-assign]
    await embedding.warmup()  # не бросает
