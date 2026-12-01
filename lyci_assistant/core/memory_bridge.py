# ============================================================
# Мост к memory_system (alpha) — граф, wiki, timeline
# ============================================================

from __future__ import annotations

import logging
import sys
from pathlib import Path

logger = logging.getLogger("lucy.memory_bridge")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


class MemoryBridge:
    """Обёртка над memory_system. При ошибке загрузки — тихий no-op."""

    def __init__(self) -> None:
        self._system = None
        try:
            from memory_system.main import MemorySystem

            self._system = MemorySystem(use_real_embeddings=False)
            logger.info("memory_system подключена")
        except Exception as error:
            logger.warning("memory_system недоступна: %s", error)

    @property
    def available(self) -> bool:
        return self._system is not None

    @property
    def source_directory(self) -> Path | None:
        return self._system.config.base_dir / 'data' if self._system else None

    def query_context(self, user_input: str) -> str:
        if not self._system:
            return ""
        try:
            context = self._system.query(user_input)
            return (context or "").strip()
        except Exception as error:
            logger.warning("Ошибка query memory_system: %s", error)
            return ""

    def ingest(
        self,
        user_text: str,
        assistant_text: str,
        facts: list[str] | None = None,
    ) -> None:
        if not self._system:
            return
        try:
            self._system.ingest(user_text, assistant_text, facts=facts or None)
        except Exception as error:
            logger.warning("Ошибка ingest memory_system: %s", error)

    # -- чтение для UI -----------------------------------------------------

    def stats(self) -> dict:
        """Счётчики графа/вики/таймлайна для экрана памяти."""
        if not self._system:
            return {}
        try:
            return self._system.stats()
        except Exception as error:  # noqa: BLE001
            logger.warning("Ошибка stats memory_system: %s", error)
            return {}

    def wiki_facts(self, query: str = "", limit: int = 100) -> list[dict]:
        """Факты wiki (с поиском по подстроке, если задан запрос)."""
        if not self._system:
            return []
        try:
            wiki = self._system.wiki
            items = wiki.search(query, top_k=limit) if query else wiki.get_all()
            return list(items)[:limit]
        except Exception as error:  # noqa: BLE001
            logger.warning("Ошибка чтения wiki: %s", error)
            return []

    def timeline(self, limit: int = 50) -> list[dict]:
        """Последние записи таймлайна (дата + реплики)."""
        if not self._system:
            return []
        try:
            return list(self._system.timeline.get_recent(limit))
        except Exception as error:  # noqa: BLE001
            logger.warning("Ошибка чтения timeline: %s", error)
            return []
