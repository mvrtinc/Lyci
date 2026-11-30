"""Общие фикстуры: путь к пакету + фейковые LLM/пул (без внешних сервисов)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from contextlib import asynccontextmanager


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class FakeLLM:
    """Подменный LLM-клиент: отдаёт заранее заданные ответы, считает вызовы.

    Позволяет тестировать оркестратор/память без сети и ключей.
    """

    def __init__(self, *, chat_json: Any = None, chat: str = "", embedding: list[float] | None = None) -> None:
        self._chat_json = chat_json
        self._chat = chat
        self._embedding = embedding or [0.1] * 8
        self.chat_calls: list[tuple[str, str]] = []
        self.embed_calls: list[list[str]] = []

    async def chat_json(self, system: str, user: str, **kw: Any) -> Any:
        self.chat_calls.append((system, user))
        if isinstance(self._chat_json, Exception):
            raise self._chat_json
        return self._chat_json

    async def chat(self, system: str, user: str, **kw: Any) -> str:
        self.chat_calls.append((system, user))
        return self._chat

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls.append(texts)
        return [self._embedding for _ in texts]

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]

    async def aclose(self) -> None:  # совместимость с LLMClient
        pass


class FakePool:
    """Минимальный asyncpg-пул для юнит-тестов (in-memory журнал запросов)."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, tuple]] = []
        self.rows: dict[str, Any] = {}   # "query-подстрока" -> ответ

    def _match(self, query: str) -> Any:
        for key, value in self.rows.items():
            if key in query:
                return value
        return None

    @asynccontextmanager
    async def acquire(self):
        yield self

    transaction = acquire

    async def fetchval(self, query: str, *args: Any) -> Any:
        self.queries.append((query, args))
        value = self._match(query)
        return 0 if value is None else value

    async def fetchrow(self, query: str, *args: Any) -> Any:
        self.queries.append((query, args))
        value = self._match(query)
        return value

    async def fetch(self, query: str, *args: Any) -> list:
        self.queries.append((query, args))
        value = self._match(query)
        return value or []

    async def execute(self, query: str, *args: Any) -> str:
        self.queries.append((query, args))
        return "UPDATE 1"


class FakeRow(dict):
    """Строка БД как dict (dict работает как Mapping для Goal.from_row)."""
    pass


# Промпты для тестов: конфиг без них неработоспособен, а хардкод в коде запрещён ТЗ.
TEST_PROMPTS = {
    "respond": "Понять реплику и выбрать режим, верни JSON.",
    "fact_extraction": "Извлеки факты, верни JSON-массив.",
    "episode_summary": "Суммируй диалог, верни JSON.",
    "morning_brief": "Сводка утра, верни JSON.",
}


def make_cfg(**overrides):
    """AppConfig с тестовыми промптами (поля перекрываются overrides)."""
    from assistant.config import AppConfig

    overrides.setdefault("prompts", dict(TEST_PROMPTS))
    return AppConfig(**overrides)
