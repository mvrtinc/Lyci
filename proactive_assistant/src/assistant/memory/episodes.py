"""Эпизодическая память: выжимки диалогов и событий (episodes).

Отличие от фактов: факт — «железное знание» (имя, проект, предпочтение),
эпизод — «что происходило» (контекст для понимания ситуации). Храним
embedding эпизода — эпизоды участвуют в гибридном поиске как источник
прошлого опыта.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

import asyncpg

from ..config import AppConfig
from ..llm.client import LLMClient
from ..logging_setup import metrics
from ..security import redact

log = logging.getLogger(__name__)


class EpisodeStore:
    """Хранилище эпизодических воспоминаний (episodes)."""

    def __init__(self, cfg: AppConfig, llm: LLMClient, pool: asyncpg.Pool) -> None:
        self.cfg = cfg
        self.llm = llm
        self.pool = pool

    async def summarize_and_store(
        self, dialog: str, user_id: int, *, kind: str = "dialog", goal_ids: list[int] | None = None,
        should_continue: Callable[[], bool] | None = None,
    ) -> int | None:
        """Сделать выжимку диалога (дешёвая LLM) и сохранить эпизод.

        Возвращает id эпизода или None (если важность ниже порога / ошибка).
        Фоновая задача — не бросает исключение.
        """
        clean = redact(dialog)
        if not clean.strip() or (should_continue is not None and not should_continue()):
            return None
        try:
            raw = await self.llm.chat_json(
                self.cfg.prompt("episode_summary"),
                f"Диалог:\n{clean}",
                temperature=0.0,
            )
            summary = str(raw.get("summary", "")).strip()
            importance = max(0.0, min(1.0, float(raw.get("importance", 0.5))))
        except Exception:  # noqa: BLE001 — фон не должен ронять агента
            log.exception("Ошибка создания эпизода")
            metrics.incr("memory.episode_errors")
            return None

        if not summary or importance < self.cfg.episode_min_importance or (should_continue is not None and not should_continue()):
            metrics.incr("memory.episode_skipped")
            return None

        try:
            embedding = await self.llm.embed_one(summary)
        except Exception:
            log.warning('Эмбеддинги недоступны: эпизод сохранится без вектора')
            embedding = None
        if should_continue is not None and not should_continue():
            return None
        row = await self.pool.fetchrow(
            """
            INSERT INTO episodes (user_id, summary, kind, importance, embedding, metadata)
            VALUES ($1, $2, $3, $4, $5::vector, $6)
            RETURNING id
            """,
            user_id, summary, kind, importance, json.dumps(embedding) if embedding else None,
            json.dumps({"goal_ids": goal_ids or raw.get("goal_ids", [])}),
        )
        metrics.incr("memory.episodes_stored")
        return int(row["id"])

    async def recent(self, user_id: int, *, limit: int = 10) -> list[dict[str, Any]]:
        """Последние эпизоды (для «наблюдения» в OODA)."""
        rows = await self.pool.fetch(
            """
            SELECT id, summary, kind, importance, happened_at
            FROM episodes
            WHERE user_id = $1
            ORDER BY happened_at DESC
            LIMIT $2
            """,
            user_id, limit,
        )
        return [dict(r) for r in rows]

    async def search(
        self, query_embedding: list[float], user_id: int, *, limit: int = 5
    ) -> list[dict[str, Any]]:
        """Поиск похожих прошлых эпизодов."""
        rows = await self.pool.fetch(
            """
            SELECT id, summary, importance, happened_at,
                   1 - (embedding <=> $1::vector) AS similarity
            FROM episodes
            WHERE user_id = $2 AND embedding IS NOT NULL
            ORDER BY embedding <=> $1::vector
            LIMIT $3
            """,
            json.dumps(query_embedding), user_id, limit,
        )
        return [dict(r) for r in rows]
