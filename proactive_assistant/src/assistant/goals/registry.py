"""Реестр целей (Goal Registry) — сердце проактивности.

Цель = структурированная незавершёнка: title, status, priority, context,
blockers, next_actions, last_touched. Именно `last_touched` питает
staleness-сканер («простаивает 3 дня» → триггер в OODA).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import asyncpg

from ..db import jsonb
from ..logging_setup import metrics

log = logging.getLogger(__name__)

VALID_STATUSES = ("pending", "in_progress", "blocked", "done")


def _str_list(value: Any) -> list[str]:
    """text[] -> list[str]: защита от того, что asyncpg отдал строку/None."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    if isinstance(value, str) and value.strip():
        return [value]
    return []


@dataclass
class Goal:
    """Цель агента."""

    id: int
    user_id: int
    title: str
    status: str = "pending"
    priority: int = 3
    context: str = ""
    blockers: list[str] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    last_touched: datetime | None = None

    @classmethod
    def from_row(cls, row: Any) -> Goal:
        return cls(
            id=row["id"], user_id=row["user_id"], title=row["title"],
            status=row["status"], priority=row["priority"], context=row["context"],
            blockers=_str_list(jsonb(row["blockers"], [])),
            next_actions=_str_list(jsonb(row["next_actions"], [])),
            metadata=jsonb(row["metadata"]),
            last_touched=row["last_touched"],
        )


class GoalRegistry:
    """CRUD + запросы к реестру целей."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    # -- создание/чтение ---------------------------------------------------

    async def create(
        self,
        user_id: int,
        title: str,
        *,
        priority: int = 3,
        context: str = "",
        next_actions: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Goal:
        row = await self.pool.fetchrow(
            """
            INSERT INTO goals (user_id, title, priority, context, next_actions, metadata)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb)
            RETURNING *
            """,
            user_id, title, max(1, min(5, priority)), context,
            _j(next_actions or []), _j(metadata or {}),
        )
        metrics.incr("goals.created")
        log.info("Создана цель #%s: %s", row["id"], title)
        return Goal.from_row(row)

    async def get(self, goal_id: int, user_id: int) -> Goal | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM goals WHERE id = $1 AND user_id = $2", goal_id, user_id
        )
        return Goal.from_row(row) if row else None

    async def list(
        self, user_id: int, *, status: str | None = None, include_done: bool = False
    ) -> list[Goal]:
        """Открытые цели, отсортированные по приоритету и свежести."""
        if status:
            rows = await self.pool.fetch(
                "SELECT * FROM goals WHERE user_id = $1 AND status = $2 "
                "ORDER BY priority, last_touched DESC",
                user_id, status,
            )
        elif include_done:
            rows = await self.pool.fetch(
                "SELECT * FROM goals WHERE user_id = $1 ORDER BY last_touched DESC", user_id
            )
        else:
            rows = await self.pool.fetch(
                "SELECT * FROM goals WHERE user_id = $1 AND status != 'done' "
                "ORDER BY priority, last_touched DESC",
                user_id,
            )
        return [Goal.from_row(r) for r in rows]

    # -- обновление --------------------------------------------------------

    async def update(self, goal_id: int, user_id: int, **fields: Any) -> Goal | None:
        """Точечное обновление. Любое изменение трогает last_touched."""
        allowed = {"title", "status", "priority", "context", "blockers", "next_actions", "metadata"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Недопустимые поля цели: {unknown}")
        if "status" in fields and fields["status"] not in VALID_STATUSES:
            raise ValueError(f"Недопустимый статус: {fields['status']}")

        sets, args, idx = [], [], 0
        for key, value in fields.items():
            idx += 1
            if key in ("blockers", "next_actions", "metadata"):
                sets.append(f"{key} = ${idx}::jsonb")
                args.append(_j(value))
            else:
                sets.append(f"{key} = ${idx}")
                args.append(value)
        idx += 1
        args.extend([goal_id, user_id])
        row = await self.pool.fetchrow(
            f"UPDATE goals SET {', '.join(sets)}, last_touched = now() "
            f"WHERE id = ${idx} AND user_id = ${idx + 1} RETURNING *",
            *args,
        )
        if row:
            metrics.incr("goals.updated")
            if fields.get("status") == "done":
                metrics.incr("goals.completed")
        return Goal.from_row(row) if row else None

    async def touch(self, goal_id: int, user_id: int) -> None:
        """Отметить активность без изменения полей (перезапускает staleness-таймер)."""
        await self.pool.execute(
            "UPDATE goals SET last_touched = now() WHERE id = $1 AND user_id = $2",
            goal_id, user_id,
        )

    # -- проактивные запросы -----------------------------------------------

    async def stale(self, user_id: int, *, days: int) -> list[Goal]:
        """Цели, которые «простаивают» дольше N дней — источник проактивности."""
        rows = await self.pool.fetch(
            """
            SELECT * FROM goals
            WHERE user_id = $1 AND status IN ('pending', 'in_progress')
              AND last_touched < now() - ($2 || ' days')::interval
            ORDER BY priority, last_touched
            """,
            user_id, str(days),
        )
        return [Goal.from_row(r) for r in rows]

    async def blocked(self, user_id: int) -> list[Goal]:
        rows = await self.pool.fetch(
            "SELECT * FROM goals WHERE user_id = $1 AND status = 'blocked' "
            "ORDER BY priority",
            user_id,
        )
        return [Goal.from_row(r) for r in rows]

    async def summary_for_prompt(self, user_id: int, *, max_goals: int = 10) -> str:
        """Человекочитаемая сводка для подстановки в промпт ориентации."""
        goals = await self.list(user_id)
        if not goals:
            return "Открытых целей нет."
        lines = [
            f"#{g.id} [{g.status}, P{g.priority}] {g.title}"
            + (f" | блокеры: {'; '.join(g.blockers)}" if g.blockers else "")
            + (f" | дальше: {'; '.join(g.next_actions)}" if g.next_actions else "")
            for g in goals[:max_goals]
        ]
        return "\n".join(lines)


def _j(value: Any) -> str:
    """JSON для asyncpg::jsonb-параметра."""
    import json

    return json.dumps(value, ensure_ascii=False)
