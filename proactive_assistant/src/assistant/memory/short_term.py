"""Краткосрочная память: скользящее окно текущего диалога.

Отдельный лёгкий класс, чтобы окно контекста было легко заменить
(например, на summarizing-window или полный чат-менеджер провайдера).
"""
from __future__ import annotations

from collections import deque
from typing import Iterable


class ShortTermMemory:
    """Окно диалога из последних N реплик (role, content)."""

    def __init__(self, window: int = 12) -> None:
        self._buf: deque[tuple[str, str]] = deque(maxlen=window)

    def add(self, role: str, content: str) -> None:
        """role: 'user' | 'assistant' | 'system'."""
        self._buf.append((role, content))

    def extend(self, items: Iterable[tuple[str, str]]) -> None:
        for role, content in items:
            self.add(role, content)

    def as_messages(self) -> list[dict[str, str]]:
        return [{"role": r, "content": c} for r, c in self._buf]

    def as_text(self, max_chars: int = 4000) -> str:
        """Выжимка окна для подстановки в промпт (не грузим LLM сырым логом)."""
        text = "\n".join(f"{r}: {c}" for r, c in self._buf)
        return text[-max_chars:]

    def clear(self) -> None:
        self._buf.clear()

    def __len__(self) -> int:
        return len(self._buf)
