"""Реестр инструментов: единый каталог того, что агент может вызывать.

Инструмент = декларативное описание (имя, JSON-схема параметров, риск)
+ асинхронная реализация. Реестр сам применяет security-правила (HITL,
PII-фильтр) и пишет аудит в actions_log — оркестратору остаётся только
выбрать режим и вызвать `run()`.
"""
from __future__ import annotations

import json
import logging
import time
import asyncio
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import asyncpg

from ..logging_setup import log_extra, metrics
from ..security import requires_hitl, redact
from ..action_trace import ActionUncertain, current_trace, trace_scope
from ..approvals import ActionSnapshot

log = logging.getLogger(__name__)

ToolFn = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class ToolSpec:
    """Описание одного инструмента."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)  # JSON Schema
    fn: ToolFn | None = None

    def schema(self) -> dict[str, Any]:
        """Схема для промпта (функциональный вызов LLM)."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    """Реестр + исполнитель инструментов с аудитом и guardrails."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool
        self._tools: dict[str, ToolSpec] = {}
        # Наблюдатель событий (GUI/WebSocket). Бизнес-логику не меняет:
        # только получает копию того, что и так пишется в actions_log.
        self.observer: Callable[[dict[str, Any]], None] | None = None
        # Host lifecycle guard. Unlike observers, it may abort execution.
        self.before_execute: Callable[[], None] | None = None
        # Host supplies a durable action scope. Failure to record intent must
        # propagate before invoking a tool, unlike best-effort UI observers.
        self.execution_context: Callable | None = None
        self.audit = None
        self._running: set = set()

    def _emit(self, **payload: Any) -> None:
        trace = current_trace()
        if trace is not None:
            payload.update(trace.payload())
        observer = self.observer
        if observer is None:
            return
        try:
            observer(payload)
        except Exception:  # noqa: BLE001 — UI не должен ронять инструмент
            log.debug("Наблюдатель инструментов упал", exc_info=True)

    # -- регистрация -------------------------------------------------------

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Инструмент '{spec.name}' уже зарегистрирован")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self._tools.values()]

    # -- исполнение --------------------------------------------------------

    async def run(self, *, trace=None, approved_action=False, **kwargs):
        task = asyncio.current_task()
        self._running.add(task)
        try:
            with trace_scope(trace, action=True):
                return await self._run(approved_action=approved_action, **kwargs)
        finally:
            self._running.discard(task)

    async def drain(self):
        tasks = [task for task in self._running if task is not asyncio.current_task()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(
        self,
        *,
        user_id: int,
        action_type: str,
        params: dict[str, Any],
        autonomy_level: int,
        risk_action_types: tuple[str, ...],
        goal_id: int | None = None,
        is_proactive: bool = False,
        mode: str = "silent",
        approved_action: bool = False,
    ) -> dict[str, Any]:
        """Выполнить инструмент: guardrails → PII-фильтр → вызов → аудит.

        Результат — всегда структура {'ok': bool, ...}, исключения не
        всплывают наверх (оркестратор должен жить при любой ошибке tool'а).
        """
        if self.before_execute is not None:
            self.before_execute()
        # 0. Валидация goal_id: локальная LLM нередко «вспоминает» несуществующие
        # id (копирует пример из промпта) — FK-ошибка в actions_log
        # раньше убивала весь цикл действия вместе с аудитом
        goal_id = await self._resolve_goal_id(goal_id)

        spec = self._tools.get(action_type)
        if spec is None:
            await self._audit(user_id, action_type, params, {"error": "unknown tool"},
                              "failed", goal_id, mode, is_proactive)
            metrics.incr("tools.unknown")
            return {"ok": False, "error": f"Инструмент '{action_type}' не найден"}

        started = time.perf_counter()
        self._emit(kind="started", action=action_type, params=_redact_params(params),
                   mode=mode, goal_id=goal_id)
        # 1. HITL-guardrail (risk-список + уровень автономии)
        verdict = requires_hitl(
            action_type, params,
            autonomy_level=autonomy_level, risk_action_types=risk_action_types,
        )
        if verdict.requires_hitl and not (approved_action and self.audit is not None):
            await self._audit(user_id, action_type, params, {"reason": verdict.reason},
                              "rejected", goal_id, mode, is_proactive)
            metrics.incr("tools.hitl_required")
            self._emit(kind="hitl_required", action=action_type,
                       reason=verdict.reason, mode=mode)
            return {"ok": False, "requires_hitl": True, "reason": verdict.reason, "trace": current_trace().payload()}

        # 2. Фильтрация PII в параметрах (пароли/паспорта не должны улететь в tool)
        safe_params = _redact_params(params)
        trace = current_trace()
        # Approval binds the original parameters, before the tool's PII filter.
        action_hash = ActionSnapshot.capture(action_type, params).action_hash
        if self.audit is not None:
            if not approved_action:
                async with self.pool.acquire() as db:
                    async with db.transaction():
                        await self.audit.propose(db, trace, user_id, action_type, action_hash)
            await self.audit.claim(trace, user_id, action_type, action_hash)

        # 3. Вызов с аудитом
        await self._audit(user_id, action_type, safe_params, {}, "started", goal_id, mode, is_proactive)
        if self.before_execute is not None:
            self.before_execute()
        try:
            assert spec.fn is not None
            with self.execution_context(action_type) if self.execution_context else nullcontext() as outcome:
                result = await spec.fn(safe_params)
                if outcome is not None and isinstance(result, dict) and result.get('ok') is False:
                    outcome['state'] = 'failed'
        except BaseException as exc:
            if self.audit is not None:
                try:
                    await self.audit.finish(trace, user_id, 'unknown')
                finally:
                    self._emit(kind='finished', action=action_type, ok=False, error='Результат действия неизвестен; проверьте его перед повтором')
                    raise ActionUncertain('Результат инструмента неизвестен; повтор запрещён') from exc
            if not isinstance(exc, Exception):
                raise
            if self.before_execute is not None:
                self.before_execute()
            log.exception("Инструмент %s упал", action_type)
            metrics.incr("tools.failed")
            await self._audit(user_id, action_type, safe_params, {"error": str(exc)},
                              "failed", goal_id, mode, is_proactive)
            self._emit(kind="finished", action=action_type, ok=False,
                       error=str(exc), duration_ms=round((time.perf_counter() - started) * 1000))
            return {"ok": False, "error": str(exc)}

        metrics.incr("tools.succeeded")
        try:
            if self.audit is not None:
                await self.audit.finish(trace, user_id, 'failed' if isinstance(result, dict) and result.get('ok') is False else 'completed')
            await self._audit(user_id, action_type, safe_params, _jsonable(result),
                              "succeeded", goal_id, mode, is_proactive)
        except Exception as exc:
            self._emit(kind='finished', action=action_type, ok=False, error='Не удалось сохранить результат действия')
            raise ActionUncertain('Не удалось сохранить результат; повтор запрещён') from exc
        self._emit(kind="finished", action=action_type, ok=True,
                   result=_jsonable(result),
                   duration_ms=round((time.perf_counter() - started) * 1000))
        return {"ok": True, "result": result}

    # -- аудит -------------------------------------------------------------

    async def _resolve_goal_id(self, goal_id: Any) -> int | None:
        """Оставить только реально существующую цель (иначе NULL)."""
        if not isinstance(goal_id, int) or goal_id <= 0:
            return None
        try:
            exists = await self.pool.fetchval(
                "SELECT 1 FROM goals WHERE id = $1", goal_id
            )
        except Exception:  # noqa: BLE001 — аудит не должен ронять действие
            log.warning("Не удалось проверить goal_id=%s", goal_id, exc_info=True)
            return None
        if not exists:
            log.warning("goal_id=%s не найден в goals — записываем без цели", goal_id)
            return None
        return goal_id

    async def _audit(
        self, user_id: int, action_type: str, params: Any, result: Any,
        status: str, goal_id: int | None, mode: str, is_proactive: bool,
    ) -> None:
        trace = current_trace()
        await self.pool.execute(
            """
            INSERT INTO actions_log
                (user_id, goal_id, mode, action_type, params, result, status, is_proactive,action_id,correlation_id,request_id)
            VALUES ($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8,$9,$10,$11)
            """,
            user_id, goal_id, mode, action_type,
            json.dumps(_jsonable(params), ensure_ascii=False),
            json.dumps(_jsonable(result), ensure_ascii=False),
            status, is_proactive,
            trace.action_id if trace else None, trace.correlation_id if trace else None, trace.request_id if trace else None,
        )
        log.info(log_extra("action", user=user_id, action=action_type, status=status, mode=mode))


def _redact_params(params: dict[str, Any]) -> dict[str, Any]:
    """Рекурсивно вычистить PII из всех строковых значений параметров."""
    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return redact(node)
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node
    return walk(dict(params))


def _jsonable(value: Any) -> Any:
    """Сериализуемое в JSON представление результата tool'а."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if hasattr(value, "__dataclass_fields__"):
        return _jsonable(vars(value))
    return str(value)
