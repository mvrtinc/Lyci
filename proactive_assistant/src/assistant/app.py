"""Сборка приложения (composition root).

Здесь НЕТ бизнес-логики: только создание и связывание компонентов.
Модульность = при желании заменить любой компонент (другой LLM-провайдер,
другой RAG, LangGraph-оркестратор) достаточно правки этого файла.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import asyncpg

from .config import AppConfig, LLMConfig, load_config
from .db import DbPool
from .migrations import apply_migrations
from .goals.registry import GoalRegistry
from .llm.base import ChatLLM, EmbeddingClient, RoutedClient
from .llm.client import LLMClient
from .llm.failover import FailoverChat
from .llm.local_embedding import LocalEmbedding
from .llm.opencode_cli import OpencodeCLIChat
from .memory.episodes import EpisodeStore
from .memory.facts import FactStore
from .ooda.orchestrator import OODAOrchestrator, Observation, OODAResult
from .rag.hybrid import DocumentStore
from .scheduler.proactive import EventBus, ProactiveScheduler
from .tools.builtin import build_tools

log = logging.getLogger(__name__)

Notifier = Callable[[str, str], Awaitable[None]]


# --- Фабрики провайдеров (единственное место, где знаем о конкретных SDK) ---

def _make_single_chat_provider(cfg: LLMConfig) -> ChatLLM:
    """Один текстовый провайдер: opencode-cli (бесплатно) или OpenAI-совместимый API."""
    if cfg.provider == "opencode_cli":
        return OpencodeCLIChat(cfg, cli_path=os.environ.get("OPENCODE_CLI_PATH", ""))
    return LLMClient(cfg)


def _make_chat_provider(cfg: LLMConfig, fallback: LLMConfig | None = None) -> ChatLLM:
    """Текстовый провайдер; при наличии fallback — устойчивый к сбоям облака."""
    primary = _make_single_chat_provider(cfg)
    if fallback is None:
        return primary
    return FailoverChat(primary, _make_single_chat_provider(fallback))


def _make_embedding_provider(cfg: LLMConfig) -> EmbeddingClient:
    """Эмбеддинги: локальная модель или OpenAI-совместимый API."""
    if cfg.provider == "local":
        return LocalEmbedding(cfg)
    return LLMClient(cfg)


async def _default_notifier(user_id: str, message: str) -> None:
    """Заглушка уведомлений: печать в лог. Заменить на Telegram/почту/GUI."""
    log.info("NOTIFY user=%s: %s", user_id, message)


async def _warmup_embeddings(provider: EmbeddingClient) -> None:
    """Фоновый прогрев модели эмбеддингов (локальная ST-модель грузится ~3 с)."""
    warmup = getattr(provider, "warmup", None)
    if warmup is None:
        return
    await warmup()


@dataclass
class Assistant:
    """Готовый к работе ассистент: I/O-слой дёргает `handle()`, всё остальное внутри."""

    cfg: AppConfig
    pool: asyncpg.Pool
    orchestrator: OODAOrchestrator
    scheduler: ProactiveScheduler
    events: EventBus
    _db: DbPool
    _warmup_task: asyncio.Task[None] | None = None

    async def wait_warmup(self, timeout: float | None = None) -> bool:
        """Дождаться фонового прогрева эмбеддингов (для тестов/диагностики).

        Возвращает True, если прогрев завершился за отведённое время.
        В обычной работе ждать не нужно: первый `embed()` сам дождётся
        модели на внутреннем lock, не блокируя event loop.
        """
        task = self._warmup_task
        if task is None or task.done():
            return True
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except asyncio.TimeoutError:
            return False
        return True

    async def handle(self, text: str, *, user_id: int = 1,
                     source: str = "user", trigger: str = "",
                     context: str = "", screen_context: str = "") -> OODAResult:
        """Вход пользователя/события → ответ ассистента.

        `context` — память интегрирующего приложения (RAG-факты, недавний
        диалог): попадает в фазу Orientation и не теряется при замене LLM.
        `screen_context` — живой фон рабочего стола (realtime): всегда
        подмешивается коротким блоком, но не становится темой ответа.
        """
        obs = Observation(
            user_id=user_id, text=text, source=source,
            is_proactive=(source != "user"), trigger=trigger,
            context=context, screen_context=screen_context,
        )
        return await self.orchestrator.handle(obs)

    async def fire(self, trigger: str) -> None:
        """Немедленно запустить проактивный триггер (утро/дайджест/staleness)."""
        await self.scheduler.fire_trigger(trigger)

    async def resolve_hitl(self, request_id: int, approved: bool,
                           *, user_id: int = 1) -> dict[str, Any]:
        """Решение пользователя по HITL-заявке («да»/«нет»)."""
        return await self.orchestrator.resolve_hitl(request_id, user_id, approved)

    async def publish_event(self, event: str, payload: dict[str, Any]) -> None:
        """Внешнее событие (git-коммит, смена статуса задачи)."""
        await self.events.publish(event, payload)

    async def shutdown(self) -> None:
        if self._warmup_task is not None and not self._warmup_task.done():
            # Прогрев не должен держать выход: отменяем и не ждём загрузку torch.
            self._warmup_task.cancel()
            try:
                await self._warmup_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 — прогрев не влияет на остановку
                log.debug("Фоновый прогрев эмбеддингов завершился с ошибкой")
        self.scheduler.stop()
        await self.scheduler.drain()
        await self.orchestrator.tools.drain()
        if self.orchestrator.tools.audit is not None:
            await self.orchestrator.tools.audit.close()
        await self._db.close()
        await self.orchestrator.main_llm.aclose()
        await self.orchestrator.cheap_llm.aclose()


async def create_assistant(
    *,
    cfg: AppConfig | None = None,
    notifier: Notifier | None = None,
    start_scheduler: bool = True,
    user_id: int = 1,
) -> Assistant:
    """Собрать ассистента из конфигурации. Точка входа для всего приложения."""
    cfg = cfg or load_config()
    if not cfg.database_dsn:
        raise RuntimeError(
            "Не задан DSN: переменная окружения ASSISTANT_DATABASE_URL "
            "(см. .env.example)"
        )

    db = DbPool(cfg.database_dsn)
    pool = await db.get_pool()
    try:
        await apply_migrations(pool)
    except Exception:
        await db.close()
        raise

    # Основная и дешёвая LLM делят chat-провайдер (у opencode-cli одна модель),
    # эмбеддинги — независимый провайдер: chat и embed не обязаны совпадать.
    chat_provider = _make_chat_provider(cfg.llm_main, cfg.llm_fallback)
    embed_provider = _make_embedding_provider(cfg.embedding)
    main_llm = RoutedClient(chat_provider, embed_provider)
    cheap_llm = RoutedClient(
        _make_chat_provider(cfg.llm_cheap, cfg.llm_fallback), embed_provider,
    )

    documents = DocumentStore(embed_provider, pool)
    facts = FactStore(cfg, cheap_llm, pool)
    episodes = EpisodeStore(cfg, cheap_llm, pool)
    goals = GoalRegistry(pool)
    notify = notifier or _default_notifier

    tools = build_tools(pool=pool, documents=documents, goals=goals,
                        fact_store=facts, notify=notify)

    orchestrator = OODAOrchestrator(
        cfg, main_llm, cheap_llm, pool,
        documents=documents, facts=facts, episodes=episodes,
        goals=goals, tools=tools, notify=notify,
    )
    from .action_audit import ActionAudit
    tools.audit = ActionAudit(pool)
    try:
        await tools.audit.start()
    except BaseException:
        await db.close()
        await main_llm.aclose()
        await cheap_llm.aclose()
        raise

    try:
        events = EventBus()
        scheduler = ProactiveScheduler(
            cfg, orchestrator, events, user_id=user_id,
        )
        if start_scheduler:
            scheduler.start()

        # Прогрев эмбеддингов идёт фоном: старт движка не ждёт torch/импорт
        # sentence-transformers (~20 с), а первый `embed()` сам дождётся модели
        # на внутреннем lock — без гонки и повторной загрузки.
        warmup_task = asyncio.create_task(
            _warmup_embeddings(embed_provider), name="embed-warmup",
        )

        return Assistant(
            cfg=cfg, pool=pool, orchestrator=orchestrator,
            scheduler=scheduler, events=events, _db=db,
            _warmup_task=warmup_task,
        )
    except BaseException:
        await tools.audit.close()
        await db.close()
        await main_llm.aclose()
        await cheap_llm.aclose()
        raise
