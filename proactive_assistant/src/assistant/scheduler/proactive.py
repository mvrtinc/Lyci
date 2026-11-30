"""Проактивный планировщик: агент «просыпается» сам.

Три источника наблюдений (все рождают `Observation` → обычный OODA-цикл):

1. Временные триггеры (cron, APScheduler):
   - утренняя проверка незавершенок;
   - еженедельный дайджест.
2. События (событийная шина в процессе): новый коммит, статус задачи.
3. Staleness-скан: цель «простаивает 3 дня» → напоминание.

Каждое проактивное действие проходит ОБЩИЕ guardrails оркестратора
(бюджет 3/день, автономия, HITL) — планировщик не имеет права их обходить.
"""
from __future__ import annotations

import logging
import asyncio
from functools import wraps
from typing import Any, Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from ..config import AppConfig
from ..logging_setup import log_extra, metrics
from ..ooda.orchestrator import Observation, OODAOrchestrator
from ..action_trace import ActionTrace, trace_scope
from ..approvals import ActionSnapshot
from uuid import uuid4

log = logging.getLogger(__name__)

# Тип обработчика события: имя события -> полезная нагрузка
EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


def tracked_job(function):
    @wraps(function)
    async def wrapped(self, *args, **kwargs):
        task = asyncio.current_task()
        self._running.add(task)
        try:
            return await function(self, *args, **kwargs)
        finally:
            self._running.discard(task)
    return wrapped


class EventBus:
    """Простая внутрипроцессная событийная шина.

    Производители (hooks git/CI/задач) публикуют события, подписчики
    (оркестратор) получают их. Замена на Redis/NATS при масштабировании
    = тот же интерфейс publish/subscribe.
    """

    def __init__(self) -> None:
        self._subs: dict[str, list[EventHandler]] = {}

    def subscribe(self, event: str, handler: EventHandler) -> None:
        self._subs.setdefault(event, []).append(handler)

    async def publish(self, event: str, payload: dict[str, Any]) -> None:
        for handler in self._subs.get(event, []):
            try:
                await handler({"event": event, **payload})
            except Exception:  # noqa: BLE001 — слушатель не должен ломать шину
                log.exception("Обработчик события %s упал", event)
            metrics.incr(f"events.{event}")


class ProactiveScheduler:
    """Планировщик фоновых триггеров (APScheduler, тот же процесс)."""

    def __init__(
        self,
        cfg: AppConfig,
        orchestrator: OODAOrchestrator,
        events: EventBus,
        *,
        user_id: int,
        morning_brief: Any = None,  # Callable[[int], Awaitable[str]] | None
    ) -> None:
        self.cfg = cfg
        self.orchestrator = orchestrator
        self.events = events
        self.user_id = user_id
        self.morning_brief = morning_brief
        self.scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
        self._running: set = set()

    # -- запуск ------------------------------------------------------------

    def start(self) -> None:
        """Зарегистрировать все триггеры и запустить планировщик."""
        sched = self.cfg.scheduler

        # 1. Утренняя проверка (cron из конфига)
        self.scheduler.add_job(
            self._morning_check,
            CronTrigger.from_crontab(sched.get("morning_check_cron", "0 9 * * *")),
            id="morning_check",
            name="Утренняя проверка незавершенок",
            misfire_grace_time=3600,
        )

        # 2. Еженедельный дайджест
        self.scheduler.add_job(
            self._weekly_digest,
            CronTrigger.from_crontab(sched.get("weekly_digest_cron", "0 18 * * 5")),
            id="weekly_digest",
            name="Еженедельный дайджест",
            misfire_grace_time=3600,
        )

        # 3. Staleness-скан простаивающих целей
        self.scheduler.add_job(
            self._staleness_scan,
            "interval",
            minutes=int(sched.get("staleness_scan_interval_min", 360)),
            id="staleness_scan",
            name="Скан простаивающих целей",
        )

        # 4. Фоновая консолидация памяти
        self.scheduler.add_job(
            self._consolidate_memory,
            "interval",
            minutes=int(sched.get("fact_consolidation_interval_min", 720)),
            id="fact_consolidation",
            name="Консолидация фактов памяти",
        )

        # 5. Событийная шина: события -> наблюдения
        self.events.subscribe("task.status_changed", self._on_task_event)
        self.events.subscribe("git.commit", self._on_git_event)

        self.scheduler.start()
        log.info("Планировщик запущен: %d задач", len(self.scheduler.get_jobs()))

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def drain(self):
        await asyncio.sleep(0)
        tasks = [task for task in self._running if task is not asyncio.current_task()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- временные триггеры -------------------------------------------------

    @tracked_job
    async def _morning_check(self) -> None:
        """Утро: показать незавершенки и предложить шаг."""
        goals = await self.orchestrator.goals.list(self.user_id)
        obs = Observation(
            user_id=self.user_id,
            text="Утренняя проверка: какие цели открыты и что можно сделать сегодня?",
            source="scheduler", is_proactive=True, trigger="morning_check",
        )
        log.info(log_extra("trigger", name="morning_check", open_goals=len(goals)))
        await self.orchestrator.handle(obs)

    @tracked_job
    async def _weekly_digest(self) -> None:
        obs = Observation(
            user_id=self.user_id,
            text="Еженедельный дайджест: подведи итоги недели по целям и событиям.",
            source="scheduler", is_proactive=True, trigger="weekly_digest",
        )
        log.info(log_extra("trigger", name="weekly_digest"))
        await self.orchestrator.handle(obs)

    # -- staleness ----------------------------------------------------------

    @tracked_job
    async def _staleness_scan(self) -> None:
        """Напомнить о целях, которые «простаивают» дольше N дней."""
        stale = await self.orchestrator.goals.stale(
            self.user_id, days=self.cfg.staleness_days
        )
        if not stale:
            return
        # Одно наблюдение на скан (бюджет тратится ровно на 1 проактивное действие)
        text = "Цели простаивают: " + "; ".join(
            f"#{g.id} {g.title} (без изменений с {g.last_touched:%d.%m})" for g in stale[:5]
        )
        obs = Observation(
            user_id=self.user_id, text=text,
            source="scheduler", is_proactive=True, trigger="staleness_scan",
        )
        log.info(log_extra("trigger", name="staleness_scan", stale=len(stale)))
        await self.orchestrator.handle(obs)

    @tracked_job
    async def _consolidate_memory(self) -> None:
        audit = getattr(self.orchestrator.tools, 'audit', None)
        if audit is None:
            return await self._consolidate()
        with trace_scope(ActionTrace(str(uuid4()), is_proactive=True), action=True) as trace:
            snapshot = ActionSnapshot.capture('memory_consolidation', {})
            async with audit.operation(trace, self.user_id, snapshot.action_type, snapshot.action_hash):
                await self._consolidate()

    async def _consolidate(self) -> None:
        """Дедупликация/консолидация фактов — чисто фоновая задача."""
        merged = await self.orchestrator.facts.consolidate(self.user_id)
        await self.orchestrator.documents.reembed_missing()
        log.info(log_extra("consolidation", merged=merged))

    # -- событийные триггеры -------------------------------------------------

    @tracked_job
    async def _on_task_event(self, payload: dict[str, Any]) -> None:
        """Смена статуса задачи во внешней системе."""
        obs = Observation(
            user_id=payload.get("user_id", self.user_id),
            text=f"Событие: задача '{payload.get('title', '?')}' -> {payload.get('status', '?')}",
            source="event", is_proactive=True, trigger="task.status_changed",
        )
        await self.orchestrator.handle(obs)

    @tracked_job
    async def _on_git_event(self, payload: dict[str, Any]) -> None:
        """Новый коммит: возможно, цель закрыта — предложить обновить статус."""
        obs = Observation(
            user_id=payload.get("user_id", self.user_id),
            text=(f"Событие git: коммит '{payload.get('subject', '?')}' "
                  f"в ветке {payload.get('branch', '?')}. Возможно, цель закрыта — предложи обновление."),
            source="event", is_proactive=True, trigger="git.commit",
        )
        await self.orchestrator.handle(obs)

    # -- ручной запуск (для тестов/CLI) --------------------------------------

    async def fire_trigger(self, name: str) -> None:
        """Немедленно запустить триггер по имени (миграция/отладка)."""
        jobs = {job.id: job for job in self.scheduler.get_jobs()} if self.scheduler.running else {}
        job = jobs.get(name)
        if job:
            await job.func()
        else:
            await getattr(self, f"_{name}")()
