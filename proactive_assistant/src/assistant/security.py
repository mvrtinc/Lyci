"""Безопасность: фильтрация PII и правила рискованных действий.

Два независимых барьера:
1. `redact()` — чистит ПАРОЛИ/ПАСПОРТА/КАРТЫ из текста ДО сохранения в память,
   логи и промпты (data-in-motion и data-at-rest).
2. `requires_hitl()` — определяет, нужно ли разрешение Human-in-the-Loop
   для конкретного действия (плюс уровень автономии).

Оба — чистые функции, легко тестируются и заменяются.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass

# Паттерны чувствительных данных. Работаем по русским и международным форматам.
_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("credentials", re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/@]+:[^\s/@]+@")),
    ("secret_field", re.compile(
        r'''(?i)["']?\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|authorization|x-lyci-token|password|passwd|pwd)["']?\s*[:=]\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}]+)''')),
    ("password", re.compile(
        r"(?i)\b(password|passwd|pwd|пароль|логин\s*и\s*пароль)\b\s*[:=]?\s*\S+")),
    ("api_key", re.compile(
        r"\b(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b")),
    ("card", re.compile(r"\b(?:\d[ -]?){13,19}\b")),                     # номера карт/телефонов длинных
    ("passport", re.compile(
        r"\b(?:паспорт\s*(?:серии\s*)?\d{4}[\s-]?\d{6}|серия\s*\d{4}\s*номер\s*\d{6})\b", re.I)),
    ("snils", re.compile(r"\b\d{3}-\d{3}-\d{3}\s+\d{2}\b")),
    ("inn", re.compile(r"\b\d{10}(\d{2})?\b")),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),               # email — PII по умолчанию
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}")),
]

REDACTED = "[REDACTED]"
_secrets: set[str] = set()
_secrets_lock = threading.Lock()


def register_secret(value: str) -> None:
    """Скрывать также настроенные ключи, встречающиеся без имени поля."""
    if value:
        with _secrets_lock:
            _secrets.add(value)


def redact(text: str) -> str:
    """Заменить найденные PII на [REDACTED]."""
    if not text:
        return text
    with _secrets_lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    for _name, pattern in _PII_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def find_pii(text: str) -> list[str]:
    """Список типов PII, найденных в тексте (для логирования и тестов)."""
    return [name for name, pattern in _PII_PATTERNS if pattern.search(text)]


# --- Рискованные действия ---------------------------------------------------

@dataclass(frozen=True)
class RiskVerdict:
    """Решение о необходимости Human-in-the-Loop."""

    requires_hitl: bool
    reason: str = ""


def requires_hitl(
    action_type: str,
    params: dict,
    *,
    autonomy_level: int,
    risk_action_types: tuple[str, ...],
) -> RiskVerdict:
    """Определить, нужно ли разрешение пользователя на действие.

    Правила (в порядке приоритета):
    1. Тип в списке рискованных (`risk_action_types`) — всегда HITL.
    2. L0/L1: агент вообще не выполняет изменяющие действия (только ответ/напоминание).
    3. L2/L3: мелкие безопасные — сам; всё, что выходит за рамки черновика, — HITL.
    4. L4: мелкое сам, крупное (по списку рискованных и выше) — с разрешения.
    """
    if action_type in risk_action_types:
        return RiskVerdict(True, f"действие '{action_type}' в списке рискованных")

    if autonomy_level <= 1:
        return RiskVerdict(True, f"уровень автономии L{autonomy_level}: изменения запрещены")

    # Мелкие безопасные действия (L2+) не требуют HITL.
    # notify_user — просто показать сообщение пользователю в интерфейсе
    # (не наружу), поэтому он безопасен как answer/log_note.
    # add_document — пишет в RAG-память, обратимо через delete_document.
    # Системные инструменты (open_*/create_*/move/copy/delete) подтверждают
    # САМИ через GUI-диалог SystemController (ConfirmBridge): необратимые
    # операции всегда спрашивают вручную. Консервативный HITL для них
    # означал бы заявку в очередь, которую Люси не показывает, — действие
    # зависло бы навсегда.
    # web_search/fetch_page — только чтение публичных страниц (SSRF-защита
    # внутри WebSearch), поэтому HITL не нужен.
    if action_type in {"answer", "search_memory", "search_documents", "log_note",
                       "create_draft", "update_goal_status", "add_goal", "notify_user",
                       "add_document",
                       "open_url", "launch_app", "open_path", "list_dir",
                       "create_dir", "create_file",
                       "read_file", "write_file", "verify_file", "search_files", "find_apps", "assistant_info",
                       "move_path", "copy_path", "delete_path",
                       "web_search", "fetch_page"}:
        return RiskVerdict(False)

    if autonomy_level >= 4 and action_type in {"run_task", "schedule_job", "update_document"}:
        return RiskVerdict(False)  # L4: мелкое — сам

    # Неизвестное/достаточно новое действие — консервативно спрашиваем
    return RiskVerdict(True, f"действие '{action_type}' требует подтверждения на L{autonomy_level}")
