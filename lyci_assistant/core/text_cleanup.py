# ============================================================
# Очистка текста ответов перед показом и озвучкой
# ============================================================

from __future__ import annotations

import re

# Unicode-эмодзи + частые символы, которые TTS пытается прочитать
_EMOJI_RE = re.compile(
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002702-\U000027B0"
    "\U000024C2-\U0001F251"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000026FF"
    "\U0000200D"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)

# Вариационные селекторы и zero-width joiner
_VARIATION_RE = re.compile(r"[\uFE0E\uFE0F\u200D]")

_MARKDOWN_RE = re.compile(r"[#*_`]")


def strip_emojis(text: str) -> str:
    """Убрать эмодзи и декоративные символы из текста."""
    if not text:
        return ""
    cleaned = _VARIATION_RE.sub("", text)
    cleaned = _EMOJI_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def clean_for_display(text: str) -> str:
    """Текст для чата и субтитров — без эмодзи."""
    return strip_emojis(text)


def clean_for_speech(text: str) -> str:
    """Текст для TTS — без эмодзи и markdown."""
    if not text:
        return ""
    text = strip_emojis(text)
    text = _MARKDOWN_RE.sub("", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()
