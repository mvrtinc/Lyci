# ============================================================
# Хранилище актуального состояния рабочего стола и речи
# ============================================================
"""Единый потокобезопасный снимок контекста.

Пишут: vision-loop (экран), audio-worker (речь), GUI (пауза).
Читает: ReplyPipeline (промпт) и AudioManager (barge-in).

`epoch` — поколение запроса. Каждая новая реплика пользователя и каждый
barge-in увеличивают его; ответы, сгенерированные для старого epoch,
отбрасываются и не озвучиваются.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ScreenSnapshot:
    """Один кадр состояния рабочего стола."""

    ts: float
    window_title: str
    process_name: str
    ocr_text: str = ""
    description: str = ""
    image_hash: int = 0
    width: int = 0
    height: int = 0


@dataclass(frozen=True, slots=True)
class PromptContext:
    """Срез контекста для промпта (без ссылок на изменяемые объекты)."""

    window_title: str
    process_name: str
    ocr_text: str
    description: str
    age: float
    idle_seconds: float


class ContextManager:
    """Актуальное состояние: последний экран, простой, речь, epoch."""

    def __init__(self, history: int = 5) -> None:
        self._lock = threading.RLock()
        self._screen: ScreenSnapshot | None = None
        self._history: list[ScreenSnapshot] = []
        self._history_max = max(1, history)
        self._idle_seconds = 0.0
        self._speaking = False
        self._paused = False
        self._epoch = 0

    # -- запись (vision-loop / audio-worker / GUI) -------------------------
    def update_screen(self, snapshot: ScreenSnapshot) -> None:
        with self._lock:
            self._screen = snapshot
            self._history.append(snapshot)
            del self._history[:-self._history_max]

    def update_idle(self, seconds: float) -> None:
        with self._lock:
            self._idle_seconds = max(0.0, float(seconds))

    def set_speaking(self, value: bool) -> None:
        with self._lock:
            self._speaking = bool(value)

    def set_paused(self, value: bool) -> None:
        with self._lock:
            self._paused = bool(value)

    def bump_epoch(self) -> int:
        """Новая реплика или barge-in: все старые ответы устарели."""
        with self._lock:
            self._epoch += 1
            return self._epoch

    def clear(self) -> None:
        """Сбросить экран (например, при паузе мониторинга)."""
        with self._lock:
            self._screen = None
            self._history.clear()

    # -- чтение -----------------------------------------------------------
    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    @property
    def speaking(self) -> bool:
        with self._lock:
            return self._speaking

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def idle_seconds(self) -> float:
        with self._lock:
            return self._idle_seconds

    def snapshot(self, *, max_age: float = 30.0) -> PromptContext | None:
        with self._lock:
            screen = self._screen
            if screen is None:
                return None
            age = time.monotonic() - screen.ts
            if max_age > 0 and age > max_age:
                return None
            return PromptContext(
                window_title=screen.window_title,
                process_name=screen.process_name,
                ocr_text=screen.ocr_text,
                description=screen.description,
                age=age,
                idle_seconds=self._idle_seconds,
            )

    def prompt_block(
        self, *, max_age: float = 30.0, max_chars: int = 700,
    ) -> str:
        """Короткий блок для промпта. Готов всегда — на запросе не ждём.

        Держим ≤ 700 символов: иначе контекст экрана замедляет LLM сильнее,
        чем помогает.
        """
        ctx = self.snapshot(max_age=max_age)
        if ctx is None:
            return ""
        window = (ctx.window_title or "без названия").strip()
        process = (ctx.process_name or "неизвестно").strip()
        lines = [
            f"Сейчас на экране ({ctx.age:.0f} с назад): {process} — «{window}»"
        ]
        body = (ctx.description or ctx.ocr_text or "").strip()
        if body:
            lines.append(
                "Текст/содержимое: " + " ".join(body.split())[:max_chars]
            )
        if ctx.idle_seconds >= 30:
            lines.append(f"Пользователь бездействует ~{ctx.idle_seconds:.0f} с.")
        return "\n".join(lines)
