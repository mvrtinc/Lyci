from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("memory_system.timeline")


class TimelineStore:
    """
    Хронология диалогов — последовательная лента всех сообщений.
    Формат одной записи: {"user": ..., "assistant": ..., "timestamp": ...}
    """

    def __init__(self, persist_path: Path | str | None = None):
        self._entries: list[dict[str, Any]] = []
        self._persist_path = Path(persist_path) if persist_path else None
        if self._persist_path and self._persist_path.exists():
            self._load()

    def add(self, user_text: str, assistant_text: str) -> None:
        entry = {
            "user": user_text,
            "assistant": assistant_text,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self._entries.append(entry)
        self._save()

    def get_recent(self, n: int = 10) -> list[dict[str, Any]]:
        return self._entries[-n:]

    def get_all(self) -> list[dict[str, Any]]:
        return list(self._entries)

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        words = set(query.lower().split())
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in self._entries:
            text = f"{entry.get('user', '')} {entry.get('assistant', '')}".lower()
            overlap = len(words & set(text.split()))
            scored.append((overlap, entry))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [e for _, e in scored[:top_k] if _ > 0]

    @property
    def count(self) -> int:
        return len(self._entries)

    def _save(self) -> None:
        if not self._persist_path:
            return
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._persist_path, "w", encoding="utf-8") as f:
            for entry in self._entries:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _load(self) -> None:
        if not self._persist_path or not self._persist_path.exists():
            return
        self._entries.clear()
        try:
            with open(self._persist_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        self._entries.append(json.loads(line))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Ошибка загрузки timeline: %s", e)
