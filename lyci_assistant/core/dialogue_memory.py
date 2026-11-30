# ============================================================
# Недавние диалоги из jsonl — контекст и восстановление сессии
# ============================================================

import json
import logging
from pathlib import Path

logger = logging.getLogger("lucy.dialogue")

DEFAULT_DIALOGUE_TURNS = 8


def load_recent_exchanges(dialogues_dir: Path, limit: int = DEFAULT_DIALOGUE_TURNS) -> list[tuple[str, str]]:
    """Последние N пар реплик из всех сохранённых диалогов."""
    if not dialogues_dir.exists():
        return []

    entries: list[tuple[str, str]] = []
    for path in sorted(dialogues_dir.glob("*.jsonl")):
        try:
            with open(path, encoding="utf-8") as file:
                for line in file:
                    line = line.strip()
                    if not line:
                        continue
                    data = json.loads(line)
                    user = str(data.get("user", "")).strip()
                    assistant = str(data.get("assistant", "")).strip()
                    if user or assistant:
                        entries.append((user, assistant))
        except (json.JSONDecodeError, OSError) as error:
            logger.warning("Не удалось прочитать %s: %s", path, error)

    return entries[-limit:]


def format_dialogue_context(exchanges: list[tuple[str, str]]) -> str:
    if not exchanges:
        return ""

    lines: list[str] = []
    for user, assistant in exchanges:
        if user:
            lines.append(f"Пользователь: {user}")
        if assistant:
            lines.append(f"Люси: {assistant}")
    return "\n".join(lines)
