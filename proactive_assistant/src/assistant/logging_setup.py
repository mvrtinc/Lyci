"""Логирование и метрики.

Метрики — простой in-process счётчик с периодическим сбросом в лог
(структурированные строки `metric name=value`). Для прод-интеграции с
Prometheus достаточно заменить реализацию Metrics на prometheus_client —
интерфейс (incr/observe) сохраняется.
"""
from __future__ import annotations

import logging
import copy
import sys
import threading
from collections import defaultdict
from typing import Any

from .security import redact

_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"


class RedactingFormatter(logging.Formatter):
    """Фильтровать итоговую строку, включая traceback, для каждого handler."""

    def format(self, record: logging.LogRecord) -> str:
        safe_record = copy.copy(record)
        safe_record.exc_text = None
        return redact(super().format(safe_record))


def setup_logging(level: int = logging.INFO) -> None:
    """Консольное логирование в UTF-8 (Windows-совместимо)."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(RedactingFormatter(_FORMAT, datefmt="%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)


class Metrics:
    """Потокобезопасные счётчики/таймеры приложения."""

    def __init__(self) -> None:
        self._counters: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    def incr(self, name: str, value: int = 1) -> None:
        with self._lock:
            self._counters[name] += value

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counters)

    def dump(self) -> str:
        return " ".join(f"{k}={v}" for k, v in sorted(self.snapshot().items())) or "(пусто)"


metrics = Metrics()


def log_extra(event: str, **fields: Any) -> str:
    """Единый формат события аудита для логов."""
    parts = " ".join(f"{k}={v!r}" for k, v in fields.items())
    return f"event={event} {parts}".rstrip()
