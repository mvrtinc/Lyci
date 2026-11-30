"""Фолбэк между LLM-провайдерами: облако → локальная модель.

Зачем: основная LLM в облаке быстрее и качественнее, но зависит от сети и
квот. Если она недоступна (таймаут, 4xx/5xx, нет ключа), ассистент не
должен вставать — отвечаем локальной llama. После нескольких подряд сбоев
переходим в «резервный режим» на минуту, чтобы не ждать таймаут на каждой
реплике.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from ..logging_setup import metrics

log = logging.getLogger(__name__)

_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})


def _is_transient(exc: Exception) -> bool:
    """Временная ли ошибка (перегрузка/лимит) — по коду HTTP или тексту."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        if getattr(response, "status_code", None) in _TRANSIENT_STATUS:
            return True
        current = current.__cause__ or current.__context__
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("429", "503", "high demand", "quota", "rate limit")
    )


class FailoverChat:
    """Chat-клиент с резервным провайдером.

    Реализует тот же интерфейс, что и `ChatLLM` (chat/chat_json/aclose),
    поэтому оркестратор и память не знают о существовании фолбэка.
    """

    def __init__(
        self,
        primary: Any,
        fallback: Any,
        *,
        cooldown_s: float = 60.0,
        trip_after: int = 2,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._cooldown_s = cooldown_s
        self._trip_after = max(1, int(trip_after))
        self._fails = 0
        self._down_until = 0.0

    # -- internals ---------------------------------------------------------

    def _primary_available(self) -> bool:
        return time.monotonic() >= self._down_until

    def _on_failure(self, exc: Exception) -> None:
        """Учесть сбой основной модели и, при серии сбоев, включить паузу.

        Различаем причины: 429/503 — временная перегрузка Google, через
        несколько секунд основная модель снова доступна; для них не имеет
        смысла «залипать» на минуту в резерве. Жёсткие сбои (нет сети,
        таймаут, неверный ключ) — повод уйти в резерв надолго.
        """
        self._fails += 1
        metrics.incr("llm.failover")
        log.warning("LLM: основная модель недоступна (%s) — отвечаю локальной", exc)
        if self._fails < self._trip_after:
            return
        if _is_transient(exc):
            # 429/503 проходят сами: не «залипаем» в резерве, следующая
            # реплика снова попробует основную модель.
            log.warning("LLM: временная перегрузка облака — основную модель не отключаю")
            return
        self._down_until = time.monotonic() + self._cooldown_s
        log.warning(
            "LLM: резервный режим на %.0f с (подряд сбоев: %d)",
            self._cooldown_s, self._fails,
        )

    async def _run(self, method: str, system: str, user: str, **kw: Any) -> Any:
        if self._primary_available():
            try:
                result = await getattr(self._primary, method)(system, user, **kw)
                self._fails = 0
                return result
            except Exception as exc:  # noqa: BLE001 — любой сбой = повод для фолбэка
                self._on_failure(exc)
        else:
            metrics.incr("llm.failover_sticky")
        return await getattr(self._fallback, method)(system, user, **kw)

    # -- ChatLLM -----------------------------------------------------------

    async def chat(self, system: str, user: str, **kw: Any) -> str:
        return await self._run("chat", system, user, **kw)

    async def chat_json(self, system: str, user: str, **kw: Any) -> Any:
        return await self._run("chat_json", system, user, **kw)

    async def aclose(self) -> None:
        for name, client in (("основной", self._primary), ("резервный", self._fallback)):
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 — закрытие не должно ронять shutdown
                log.exception("LLM: ошибка закрытия %s провайдера", name)
