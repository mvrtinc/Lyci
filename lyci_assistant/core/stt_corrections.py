# ============================================================
# Исправление типичных ошибок Google STT (русский + тех. слова)
# ============================================================

import re

# (ошибка, правильный вариант) — сравнение без учёта регистра
WORD_CORRECTIONS: tuple[tuple[str, str], ...] = (
    ("квн", "Qwen"),
    ("квен", "Qwen"),
    ("куэн", "Qwen"),
    ("квин", "Qwen"),
    ("q в n", "Qwen"),
    ("гига чат", "GigaChat"),
    ("гигачат", "GigaChat"),
    ("раг", "RAG"),
    ("в тубер", "VTuber"),
    ("втубер", "VTuber"),
)

# Если в фразе есть маркер «модель/нейросеть» — усиленно чиним похожие на Qwen
MODEL_CONTEXT_WORDS: tuple[str, ...] = (
    "модел",
    "нейросет",
    "нейрон",
    "qwen",
    "квн",
    "квен",
    "переключ",
    "провайдер",
    "llm",
    "мозг",
    "api",
)


def apply_stt_corrections(text: str) -> str:
    if not text.strip():
        return text

    result = text
    for wrong, right in WORD_CORRECTIONS:
        result = re.sub(
            rf"\b{re.escape(wrong)}\b",
            right,
            result,
            flags=re.IGNORECASE,
        )

    lower = result.lower()
    if any(word in lower for word in MODEL_CONTEXT_WORDS):
        result = re.sub(r"\bквн\b", "Qwen", result, flags=re.IGNORECASE)
        result = re.sub(r"\bквен\b", "Qwen", result, flags=re.IGNORECASE)
        result = re.sub(r"\bкуэн\b", "Qwen", result, flags=re.IGNORECASE)

    return result
