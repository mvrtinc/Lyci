"""Абстракции LLM-клиентов и маршрутизатор.

Система работает с двумя независимыми ролями:
- chat (chat/chat_json) — текстовые ответы LLM;
- embeddings (embed/embed_one) — векторные представления.

Провайдеры подменяются в `app.py` через фабрику, остальной код
(оркестратор, память, RAG) видит только эти интерфейсы.
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ChatLLM(Protocol):
    """Текстовый клиент LLM."""

    async def chat(self, system: str, user: str, **kw: Any) -> str: ...
    async def chat_json(self, system: str, user: str, **kw: Any) -> Any: ...
    async def aclose(self) -> None: ...


@runtime_checkable
class EmbeddingClient(Protocol):
    """Клиент эмбеддингов."""

    async def embed(self, texts: list[str]) -> list[list[float]]: ...
    async def embed_one(self, text: str) -> list[float]: ...
    async def aclose(self) -> None: ...


class RoutedClient:
    """Маршрутизатор: chat-методы → один провайдер, embed → другой.

    Нужен, потому что текстовый и векторный провайдеры — независимые
    компоненты (opencode-cli не умеет эмбеддинги, локальная модель — нет чата).
    """

    def __init__(self, chat: ChatLLM, embed: EmbeddingClient) -> None:
        self._chat = chat
        self._embed = embed

    async def chat(self, system: str, user: str, **kw: Any) -> str:
        return await self._chat.chat(system, user, **kw)

    async def chat_json(self, system: str, user: str, **kw: Any) -> Any:
        return await self._chat.chat_json(system, user, **kw)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self._embed.embed(texts)

    async def embed_one(self, text: str) -> list[float]:
        return await self._embed.embed_one(text)

    async def aclose(self) -> None:
        await self._chat.aclose()
        if self._embed is not self._chat:
            await self._embed.aclose()
