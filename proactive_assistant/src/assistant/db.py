"""Пул соединений PostgreSQL (asyncpg) и хелперы транзакций.

asyncpg выбран вместо SQLAlchemy: нам нужны нативные `vector`-литералы и
`<=>`-оператор, а слой ORM здесь только мешал бы. Вся работа с БД — через
`DbPool.pool.acquire()`.
"""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

import asyncpg

log = logging.getLogger(__name__)


def _pool_is_closed(pool: asyncpg.Pool) -> bool:
    """Пул закрыт? Совместимо с asyncpg <0.30 (is_closed) и >=0.32 (is_closing)."""
    check = getattr(pool, "is_closed", None) or getattr(pool, "is_closing")
    return bool(check())


class DbPool:
    """Лениво создаётся пул; закрывается через `await pool.close()`."""

    def __init__(self, dsn: str, *, min_size: int = 2, max_size: int = 10) -> None:
        self._dsn = dsn
        self._min = min_size
        self._max = max_size
        self._pool: asyncpg.Pool | None = None

    async def get_pool(self) -> asyncpg.Pool:
        if self._pool is None or _pool_is_closed(self._pool):
            log.info("Открываю пул PostgreSQL (max=%d)", self._max)
            self._pool = await asyncpg.create_pool(
                self._dsn, min_size=self._min, max_size=self._max, command_timeout=60
            )
        return self._pool

    async def close(self) -> None:
        if self._pool and not _pool_is_closed(self._pool):
            await self._pool.close()

    async def acquire(self) -> AsyncIterator[asyncpg.PoolConnectionProxy]:
        pool = await self.get_pool()
        async with pool.acquire() as conn:  # type: ignore[misc]
            yield conn


def jsonb(value: Any, default: Any = None) -> Any:
    """Разобрать JSONB-колонку независимо от того, как её отдал asyncpg.

    В зависимости от настроек сервера asyncpg отдаёт jsonb как dict/list
    (по умолчанию) или как JSON-строку — в обоих случаях нужен объект.
    """
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            log.warning("JSONB-колонка не разобралась: %.80r", value)
    return default if default is not None else {}


async def fetch_json(conn: Any, query: str, *args: Any) -> list[dict[str, Any]]:
    """fetch с безопасным маппингом row -> dict (для JSON-ответов агенту)."""
    rows = await conn.fetch(query, *args)
    return [dict(r) for r in rows]
