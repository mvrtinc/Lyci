from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any
from .json_file import write_json

logger = logging.getLogger("memory_system.wiki")


def _norm(text: str) -> str:
    """Ключ дедупликации: регистр, ё, пунктуация, схлопнутые пробелы."""
    lowered = text.lower().replace("ё", "е")
    no_punct = re.sub(r"[^\w\s]", " ", lowered)
    return re.sub(r"\s+", " ", no_punct).strip()


class WikiStore:
    """
    Долгосрочные знания — стабильные факты, не подверженные частому обновлению.
    Пример: "Python — язык программирования", "Люси — AI-ассистент".
    """

    def __init__(self, persist_path: Path | str | None = None):
        self._facts: list[dict[str, Any]] = []
        self._persist_path = Path(persist_path) if persist_path else None
        if self._persist_path and self._persist_path.exists():
            self._load()

    def add_fact(self, text: str, confidence: float = 1.0, source: str = "manual") -> str:
        import uuid
        clean = text.strip()
        # Дедуп: «Саша» попадала в wiki 6 раз (08.11 — 38 записей, 16 уникальных)
        key = _norm(clean)
        for existing in self._facts:
            if _norm(existing.get("text", "")) == key:
                return existing["id"]
        entry = {
            "id": f"wiki_{uuid.uuid4().hex[:8]}",
            "text": clean,
            "confidence": confidence,
            "source": source,
        }
        self._facts.append(entry)
        self._save()
        return entry["id"]

    def get_fact(self, fact_id: str) -> dict[str, Any] | None:
        for f in self._facts:
            if f["id"] == fact_id:
                return f
        return None

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        words = set(query.lower().split())
        scored: list[tuple[int, dict[str, Any]]] = []
        for fact in self._facts:
            fact_words = set(fact["text"].lower().split())
            overlap = len(words & fact_words)
            scored.append((overlap, fact))
        scored.sort(key=lambda x: (x[0], x[1].get("confidence", 0)), reverse=True)
        return [f for _, f in scored[:top_k] if _ > 0]

    def get_all(self) -> list[dict[str, Any]]:
        return list(self._facts)

    @property
    def count(self) -> int:
        return len(self._facts)

    def _save(self) -> None:
        if not self._persist_path:
            return
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self._persist_path, self._facts)

    def _load(self) -> None:
        if not self._persist_path or not self._persist_path.exists():
            return
        try:
            with open(self._persist_path, encoding="utf-8") as f:
                data = json.load(f)
            self._facts = data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Ошибка загрузки wiki: %s", e)
