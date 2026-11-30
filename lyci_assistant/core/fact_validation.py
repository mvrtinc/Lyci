# ============================================================
# Фильтрация мусорных и устаревших фактов памяти
# ============================================================

from __future__ import annotations

import re

_JUNK_EXACT = {
    "",
    "empty string",
    "пустая строка",
    "пустой строкой",
    "пустой ответ",
    "пустая строка.",
    "факты отсутствуют",
    "факты отсутствуют.",
    "фактов не обнаружено",
    "фактов не обнаружено.",
    "факты не извлечены.",
    "факты не извлечены",
    "фактов о пользователе не обнаружено.",
    "фактов о пользователе не выявлено.",
    "фактов о пользователе извлечь не удалось.",
    "полезная информация отсутствует",
    "отсутствуют конкретные факты о пользователе",
    "нет новых фактов о пользователе.",
    # Артефакты слабой LLM из промпта FACT_EXTRACTION_PROMPT (wiki.json 08.11:
    # «Строка ответа» ×5, «Каждый факт извлечен из диалога:», имя ассистента)
    "строка ответа",
    "строка ответа пустая",
    "строка ответа пустая.",
    "строка",
    "люси",
    "люси:",
    "каждый факт извлечен из диалога:",
    "пользователь: люси",
}

_JUNK_PREFIXES = (
    "имя: нет",
    "имя: люси",
    "возраст: нет",
    "возраст: не",
    "работа: нет",
    "работа: не ",
    "интересы: нет",
    "интересы: не ",
    "фактов ",
    "нет новых фактов",
    "строка ответа",
    "каждый факт извлеч",
)

_CYBERPUNK_MARKERS = (
    "киберпанк",
    "найт-сити",
    "найт сити",
    "хай-тек",
    "хакер",
    "взлом",
    "корпоративн",
    "roleplay",
    "рольпле",
)

_ASSISTANT_ABOUT_USER = (
    "пол собеседника",
    "настроение собеседника",
    "имя: люси memory",
)


def normalize_fact(fact: str) -> str:
    """Ключ дедупликации: регистр, ё, пунктуация, схлопнутые пробелы."""
    lowered = (fact or "").lower().replace("ё", "е")
    no_punct = re.sub(r"[^\w\s]", " ", lowered)
    return re.sub(r"\s+", " ", no_punct).strip()


def is_valid_user_fact(fact: str) -> bool:
    """True, если факт стоит сохранять в память о пользователе."""
    text = (fact or "").strip()
    if len(text) < 4:
        return False

    lower = text.lower().strip(" .")
    if lower in _JUNK_EXACT:
        return False
    if any(lower.startswith(prefix) for prefix in _JUNK_PREFIXES):
        return False
    if any(marker in lower for marker in _ASSISTANT_ABOUT_USER):
        return False
    if re.fullmatch(r"имя:\s*люси\.?", lower):
        return False
    if "не указан" in lower or "не указана" in lower or "неизвест" in lower:
        return False
    return True


def is_valid_lucy_fact(fact: str) -> bool:
    """True, если факт о личности Люси актуален."""
    text = (fact or "").strip()
    if len(text) < 4:
        return False
    lower = text.lower()
    return not any(marker in lower for marker in _CYBERPUNK_MARKERS)


def is_deprecated_experience(text: str) -> bool:
    """Старый опыт с cyberpunk-стилем — не подмешивать в контекст."""
    lower = (text or "").lower()
    return any(marker in lower for marker in _CYBERPUNK_MARKERS + ("чумба", "фиксёр", "пречудесно"))
