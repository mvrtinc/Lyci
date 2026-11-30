from __future__ import annotations

import logging
import random
from collections import deque
from typing import Any

from ..config import MemoryConfig, DEFAULT_CONFIG

logger = logging.getLogger("memory_system.anti_loop")


class AntiLoopingEngine:
    """
    Cooldown учитывает запросы, а не количество узлов в одном контексте.
    Частоты графа снижает MemorySystem.query. Здесь применяются штраф
    повторного использования и небольшой шум для разнообразия.
    """

    def __init__(self, config: MemoryConfig = DEFAULT_CONFIG):
        self._window = max(1, config.cooldown_window)
        self._penalty = config.cooldown_penalty
        self._noise = config.diversity_noise
        self._history: deque[set[str]] = deque(maxlen=self._window)
        self._current: set[str] | None = None

    @property
    def recent_nodes(self) -> list[str]:
        queries = list(self._history)
        if self._current:
            queries.append(self._current)
        return [node_id for query in queries for node_id in sorted(query)]

    def process_query(self) -> None:
        """Завершить предыдущий запрос, учитывая также пустые контексты."""
        if self._current is not None:
            self._history.append(self._current)
        self._current = set()

    def mark_used(self, node_id: str) -> None:
        """Пометить узел как использованный в текущем запросе."""
        if self._current is None:
            self._history.append({node_id})
        else:
            self._current.add(node_id)

    def is_on_cooldown(self, node_id: str) -> bool:
        count = sum(node_id in query for query in self._history)
        return count >= self._window // 2 + 1

    def _cooldown_multiplier(self, node_id: str) -> float:
        return self._penalty if self.is_on_cooldown(node_id) else 1.0

    def score_with_anti_loop(
        self,
        node_id: str,
        base_score: float,
        frequency: float = 1.0,
    ) -> float:
        """
        Рассчитать финальный скор узла с учётом всех трёх механизмов:
          1) adjusted = base_score * cooldown_multiplier
          2) adjusted *= (frequency / max_frequency)  — нормализация по частоте
          3) adjusted += random noise
        """
        multiplier = self._cooldown_multiplier(node_id)
        adjusted = base_score * multiplier

        # frequency — мягкий бонус: 1.0 -> *1.05, 5.0 -> *1.25, 10.0 -> *1.5
        adjusted *= 1.0 + 0.05 * min(frequency, 10.0)

        noise = random.uniform(-self._noise, self._noise)
        adjusted += noise

        return max(0.0, adjusted)

    def rank_nodes(
        self,
        candidates: list[dict[str, Any]],
        base_scores: list[float] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Отсортировать кандидатов с учётом anti-looping.
        candidates: [{"id": ..., "frequency": ..., ...}, ...]
        base_scores: если не заданы, берём frequency как базовый скор.
        """
        if not candidates:
            return []
        if base_scores is None:
            base_scores = [c.get("frequency", 1.0) for c in candidates]

        scored = []
        for cand, base in zip(candidates, base_scores):
            nid = cand.get("id", "")
            freq = cand.get("frequency", 1.0)
            final = self.score_with_anti_loop(nid, base, freq)
            scored.append((final, cand))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [c for _, c in scored]
