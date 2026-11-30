from __future__ import annotations
from ..storage.json_file import write_json

import json
import logging
from pathlib import Path

logger = logging.getLogger("memory_system.nickname")


class NicknameManager:
    """
    Хранилище прозвищ/алиасов сущностей.
    Структура: {nickname: entity_id}
    При поиске в графе учитывает алиасы как эквиваленты имён.
    """

    def __init__(self, persist_path: Path | str | None = None):
        self._aliases: dict[str, str] = {}
        self._persist_path = Path(persist_path) if persist_path else None
        if self._persist_path and self._persist_path.exists():
            self._load()

    def add_nickname(self, nickname: str, entity_id: str) -> None:
        key = nickname.lower().strip()
        if key:
            self._aliases[key] = entity_id
            self._save()

    def remove_nickname(self, nickname: str) -> None:
        key = nickname.lower().strip()
        self._aliases.pop(key, None)
        self._save()

    def resolve(self, text: str) -> str | None:
        key = text.lower().strip()
        if key in self._aliases:
            return self._aliases[key]
        for alias, eid in self._aliases.items():
            if alias in key or key in alias:
                return eid
        return None

    def get_all_aliases(self) -> dict[str, str]:
        return dict(self._aliases)

    def get_entity_ids(self) -> set[str]:
        return set(self._aliases.values())

    def _save(self) -> None:
        if not self._persist_path:
            return
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self._persist_path, self._aliases)

    def _load(self) -> None:
        if not self._persist_path or not self._persist_path.exists():
            return
        try:
            with open(self._persist_path, encoding="utf-8") as f:
                self._aliases = json.load(f)
        except (json.JSONDecodeError, OSError):
            self._aliases = {}
