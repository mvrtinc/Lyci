"""Встроенные инструменты агента.

Все — async, принимают dict параметров, возвращают JSON-сериализуемое
значение. Состояние (stores) передаётся через замыкание `build_tools`,
поэтому набор инструментов легко заменить/расширить без правки оркестратора.
"""
from __future__ import annotations

import logging
from typing import Any

from ..goals.registry import GoalRegistry
from ..rag.hybrid import DocumentStore
from ..tools.registry import ToolRegistry, ToolSpec

log = logging.getLogger(__name__)


def build_tools(
    *,
    pool: Any,  # asyncpg.Pool — для аудита в actions_log
    documents: DocumentStore,
    goals: GoalRegistry,
    fact_store: Any,  # memory.facts.FactStore — поиск фактов семантической памяти
    notify: Any,  # Callable[[str, str], Awaitable[None]] — отправка уведомления пользователю
) -> ToolRegistry:
    """Собрать реестр встроенных инструментов."""
    registry = ToolRegistry(pool)

    # --- поиск ------------------------------------------------------------

    async def search_documents(p: dict[str, Any]) -> Any:
        hits = await documents.hybrid_search(
            p["query"], int(p["user_id"]),
            limit=int(p.get("limit", 5)),
            metadata_filter=p.get("filter"),
        )
        return [
            {"id": h.id, "title": h.title, "score": round(h.score, 4),
             "excerpt": h.content[:300]}
            for h in hits
        ]

    async def search_memory(p: dict[str, Any]) -> Any:
        """Поиск фактов семантической памяти (вектор + порог confidence)."""
        query_embedding = await documents.llm.embed_one(p["query"])
        hits = await fact_store.search(
            query_embedding, int(p["user_id"]), limit=int(p.get("limit", 5))
        )
        return [{"fact": h["fact"], "confidence": h["confidence"],
                 "similarity": round(float(h["similarity"]), 3)} for h in hits]

    # --- цели -------------------------------------------------------------

    async def add_goal(p: dict[str, Any]) -> Any:
        g = await goals.create(
            int(p["user_id"]), p["title"],
            priority=int(p.get("priority", 3)),
            context=p.get("context", ""),
            next_actions=p.get("next_actions", []),
        )
        return {"goal_id": g.id, "status": g.status}

    async def update_goal(p: dict[str, Any]) -> Any:
        fields = {k: p[k] for k in ("title", "status", "priority", "context",
                                    "blockers", "next_actions") if k in p}
        g = await goals.update(int(p["goal_id"]), int(p["user_id"]), **fields)
        if g is None:
            return {"error": "цель не найдена"}
        return {"goal_id": g.id, "status": g.status, "last_touched": str(g.last_touched)}

    async def list_goals(p: dict[str, Any]) -> Any:
        items = await goals.list(int(p["user_id"]), status=p.get("status"))
        return [{"id": g.id, "title": g.title, "status": g.status,
                 "priority": g.priority, "blockers": g.blockers,
                 "next_actions": g.next_actions} for g in items]

    # --- документы и уведомления ------------------------------------------

    async def add_document(p: dict[str, Any]) -> Any:
        doc_id = await documents.add(
            int(p["user_id"]), p.get("title", ""), p["content"],
            metadata=p.get("metadata"),
        )
        return {"document_id": doc_id}

    async def notify_user(p: dict[str, Any]) -> Any:
        """Уведомление — всегда 'do_and_notify': устаревший бюджет/статус не молчим."""
        await notify(str(p["user_id"]), p["message"])
        return {"notified": True}

    async def log_note(p: dict[str, Any]) -> Any:
        """Заметка в аудит (без изменений в БД-доменах)."""
        return {"note": p.get("text", "")}

    # --- регистрация ------------------------------------------------------

    tools: list[ToolSpec] = [
        ToolSpec(
            name="search_documents",
            description="Гибридный поиск по документам пользователя (смысл + точные слова).",
            parameters={"type": "object", "required": ["query", "user_id"],
                        "properties": {"query": {"type": "string"},
                                       "user_id": {"type": "integer"},
                                       "limit": {"type": "integer"},
                                       "filter": {"type": "object"}}},
            fn=search_documents,
        ),
        ToolSpec(
            name="search_memory",
            description="Поиск фактов долговременной памяти о пользователе и проектах.",
            parameters={"type": "object", "required": ["query", "user_id"],
                        "properties": {"query": {"type": "string"},
                                       "user_id": {"type": "integer"},
                                       "limit": {"type": "integer"}}},
            fn=search_memory,
        ),
        ToolSpec(
            name="add_goal",
            description="Создать новую цель/незавершённую задачу.",
            parameters={"type": "object", "required": ["user_id", "title"],
                        "properties": {"user_id": {"type": "integer"},
                                       "title": {"type": "string"},
                                       "priority": {"type": "integer", "minimum": 1, "maximum": 5},
                                       "context": {"type": "string"},
                                       "next_actions": {"type": "array", "items": {"type": "string"}}}},
            fn=add_goal,
        ),
        ToolSpec(
            name="update_goal",
            description="Обновить цель: сменить статус, приоритет, блокеры, следующие шаги.",
            parameters={"type": "object", "required": ["user_id", "goal_id"],
                        "properties": {"user_id": {"type": "integer"},
                                       "goal_id": {"type": "integer"},
                                       "status": {"type": "string", "enum": ["pending", "in_progress", "blocked", "done"]},
                                       "priority": {"type": "integer"},
                                       "title": {"type": "string"},
                                       "context": {"type": "string"},
                                       "blockers": {"type": "array", "items": {"type": "string"}},
                                       "next_actions": {"type": "array", "items": {"type": "string"}}}},
            fn=update_goal,
        ),
        ToolSpec(
            name="list_goals",
            description="Показать реестр целей (открытые или по статусу).",
            parameters={"type": "object", "required": ["user_id"],
                        "properties": {"user_id": {"type": "integer"},
                                       "status": {"type": "string"}}},
            fn=list_goals,
        ),
        ToolSpec(
            name="add_document",
            description="Сохранить документ в долговременную память (RAG).",
            parameters={"type": "object", "required": ["user_id", "content"],
                        "properties": {"user_id": {"type": "integer"},
                                       "title": {"type": "string"},
                                       "content": {"type": "string"},
                                       "metadata": {"type": "object"}}},
            fn=add_document,
        ),
        ToolSpec(
            name="notify_user",
            description="Отправить пользователю уведомление/сообщение.",
            parameters={"type": "object", "required": ["user_id", "message"],
                        "properties": {"user_id": {"type": "integer"},
                                       "message": {"type": "string"}}},
            fn=notify_user,
        ),
        ToolSpec(
            name="log_note",
            description="Оставить заметку в журнале действий (без изменения данных).",
            parameters={"type": "object", "required": ["text"],
                        "properties": {"text": {"type": "string"}}},
            fn=log_note,
        ),
    ]
    for spec in tools:
        registry.register(spec)
    return registry
