from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict
from pathlib import Path
from .json_file import write_json

logger = logging.getLogger("memory_system.cache")


class LRUCache:
    """
    LRU-кэш с TTL для результатов поиска.
    Key: hash запроса, Value: извлечённый контекст.
    При переполнении удаляется самый старый элемент.
    """

    def __init__(self, max_size: int = 128, ttl_seconds: int = 600, persist_path: Path | None = None):
        self._max_size = max_size
        self._ttl = ttl_seconds
        self._cache: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._persist_path = persist_path
        if self._persist_path and self._persist_path.exists():
            self._load()

    def get(self, key: str) -> str | None:
        if key not in self._cache:
            self._misses += 1
            return None
        value, ts = self._cache[key]
        if time.time() - ts > self._ttl:
            del self._cache[key]
            self._misses += 1
            return None
        self._cache.move_to_end(key)
        self._hits += 1
        return value

    def put(self, key: str, value: str) -> None:
        if key in self._cache:
            self._cache.move_to_end(key)
        self._cache[key] = (value, time.time())
        if len(self._cache) > self._max_size:
            self._cache.popitem(last=False)
        self._save()

    @property
    def hit_rate(self) -> float:
        total = self._hits + self._misses
        return self._hits / total if total > 0 else 0.0

    @property
    def size(self) -> int:
        return len(self._cache)

    def clear(self) -> None:
        self._cache.clear()
        self._hits = 0
        self._misses = 0

        self._save()

    def _save(self) -> None:
        if not self._persist_path:
            return
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: v for k, v in self._cache.items()}
        write_json(self._persist_path, data)

    def _load(self) -> None:
        if not self._persist_path or not self._persist_path.exists():
            return
        try:
            with open(self._persist_path, encoding="utf-8") as f:
                data = json.load(f)
            now = time.time()
            for k, v in data.items():
                if isinstance(v, (list, tuple)) and len(v) == 2:
                    val, ts = v
                    if now - ts <= self._ttl:
                        self._cache[k] = (val, ts)
        except (json.JSONDecodeError, OSError):
            pass
