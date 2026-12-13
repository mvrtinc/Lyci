"""Загрузка конфигурации: YAML + переопределение секретов из env.

Секреты (API-ключи, DSN) живут только в переменных окружения, в YAML —
лишь имя переменной (`api_key_env`), чтобы конфиг можно было коммитить.
"""
from __future__ import annotations

import os
import sys
import shutil
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "settings.yaml"
_profile = os.getenv("LYCI_DATA_DIR", "").strip()
if _profile or getattr(sys, "frozen", False):
    _local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local")
    CONFIG_PATH = Path(_profile) / "proactive/settings.yaml" if _profile else _local / "Lyci/profile/proactive/settings.yaml"
else:
    CONFIG_PATH = DEFAULT_CONFIG_PATH


@dataclass(frozen=True)
class LLMConfig:
    """Параметры одного LLM/Embedding-провайдера."""

    provider: str = "openai"
    base_url: str = ""
    api_key_env: str = ""
    model: str = ""
    temperature: float = 0.0
    max_retries: int = 3
    timeout_s: float = 60.0
    dimensions: int = 1536
    batch_size: int = 64
    reasoning_effort: str = ""  # Gemini: "minimal"/"low"/"high"; пусто — не шлём
    proxy: str = ""             # явный HTTP(S)-прокси; пусто — без прокси

    @property
    def api_key(self) -> str:
        """API-ключ берётся из env; отсутствие — явная ошибка конфигурации."""
        key = os.environ.get(self.api_key_env, "")
        if not key and self.api_key_env:
            raise RuntimeError(
                f"Переменная окружения {self.api_key_env} не задана "
                f"(модель {self.model})"
            )
        return key


@dataclass(frozen=True)
class AppConfig:
    """Корневая конфигурация приложения."""

    database_dsn: str = ""
    llm_main: LLMConfig = field(default_factory=LLMConfig)
    llm_cheap: LLMConfig = field(default_factory=LLMConfig)
    llm_fallback: LLMConfig | None = None  # локальная модель, если облако недоступно
    embedding: LLMConfig = field(default_factory=LLMConfig)
    autonomy_level: int = 3
    daily_proactive_budget: int = 3
    staleness_days: int = 3
    risk_action_types: tuple[str, ...] = ()
    fact_confidence_threshold: float = 0.55
    consolidation_similarity: float = 0.88
    episode_min_importance: float = 0.3
    short_term_window: int = 12
    approval_ttl_seconds: float = 120.0
    respond_max_tokens: int = 700  # потолок генерации на ответ OODA
    compose_max_tokens: int = 200  # второй вызов: результат действия в ответе
    fact_min_similarity: float = 0.19  # ниже порога факт не попадает в промпт
    memory_read_mode: str = 'unified'
    episode_min_similarity: float = 0.19
    task_execution_enabled: bool = True
    task_max_steps: int = 16
    task_max_tokens: int = 8000
    task_timeout_s: float = 240.
    task_review_enabled: bool = True
    legacy_memory_read_mode: str = 'shadow'
    memory_write_mode: str = 'unified'
    memory_archive_namespaces: tuple[str, ...] = ('profile',)
    scheduler: dict[str, Any] = field(default_factory=dict)
    prompts: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if (not isinstance(self.memory_archive_namespaces, tuple) or not self.memory_archive_namespaces
                or len(set(self.memory_archive_namespaces)) != len(self.memory_archive_namespaces)
                or any(not isinstance(value, str) or not re.fullmatch(r'[\w-]{1,60}', value)
                       for value in self.memory_archive_namespaces)):
            raise ValueError('Неверные пространства источников архива')
        if self.memory_write_mode not in ('legacy', 'unified'):
            raise ValueError('Режим записи памяти должен быть legacy или unified')
        if self.legacy_memory_read_mode not in ('off', 'shadow', 'unified'):
            raise ValueError('Режим старой памяти должен быть off, shadow или unified')
        if not 1 <= self.task_max_steps <= 32 or not 256 <= self.task_max_tokens <= 16000 or not 1 <= self.task_timeout_s <= 300:
            raise ValueError('Недопустимые лимиты выполнения задачи')
        if self.memory_read_mode not in ('legacy', 'shadow', 'unified'):
            raise ValueError('Режим памяти должен быть legacy, shadow или unified')
        for value in (self.episode_min_similarity, self.fact_min_similarity):
            if not math.isfinite(value) or not -1 <= value <= 1:
                raise ValueError('Порог сходства должен быть конечным числом от -1 до 1')

    def prompt(self, name: str) -> str:
        """Достать промпт по имени; отсутствие промпта — ошибка конфигурации."""
        try:
            return self.prompts[name]
        except KeyError as exc:
            raise KeyError(f"Промпт '{name}' не задан в config/settings.yaml") from exc


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    """Загрузить конфигурацию из YAML, применив env-переопределения."""
    if path == CONFIG_PATH and not path.exists() and path != DEFAULT_CONFIG_PATH:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(DEFAULT_CONFIG_PATH, path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))

    def llm(section: dict[str, Any]) -> LLMConfig:
        return LLMConfig(**section)

    aut = raw.get("autonomy", {})
    mem = raw.get("memory", {})
    namespaces = mem.get('archive_namespaces', ['profile'])
    if not isinstance(namespaces, (list, tuple)):
        raise ValueError('archive_namespaces должен быть списком')
    fallback_raw = raw.get("llm", {}).get("fallback")

    return AppConfig(
        database_dsn=os.environ.get("ASSISTANT_DATABASE_URL", raw.get("database", {}).get("dsn", "")),
        llm_main=llm(raw["llm"]["main"]),
        llm_cheap=llm(raw["llm"]["cheap"]),
        llm_fallback=llm(fallback_raw) if fallback_raw else None,
        embedding=llm(raw["embedding"]),
        autonomy_level=int(aut.get("level", 3)),
        daily_proactive_budget=int(aut.get("daily_proactive_budget", 3)),
        staleness_days=int(aut.get("staleness_days", 3)),
        risk_action_types=tuple(aut.get("risk_action_types", ())),
        fact_confidence_threshold=float(mem.get("fact_confidence_threshold", 0.55)),
        consolidation_similarity=float(mem.get("consolidation_similarity", 0.88)),
        episode_min_importance=float(mem.get("episode_min_importance", 0.3)),
        short_term_window=int(mem.get("short_term_window", 12)),
        memory_read_mode=str(mem.get('read_mode', 'unified')),
        memory_write_mode=str(mem.get('write_mode', 'unified')),
        memory_archive_namespaces=tuple(namespaces),
        legacy_memory_read_mode=str(mem.get('legacy_read_mode', 'shadow')),
        episode_min_similarity=float(mem.get('episode_min_similarity', 0.19)),
        task_execution_enabled=bool(raw.get('tasks', {}).get('enabled', True)),
        task_max_steps=int(raw.get('tasks', {}).get('max_steps', 16)),
        task_max_tokens=int(raw.get('tasks', {}).get('max_tokens', 8000)),
        task_timeout_s=float(raw.get('tasks', {}).get('timeout_s', 240)),
        task_review_enabled=bool(raw.get('tasks', {}).get('review_enabled', True)),
        approval_ttl_seconds=float(raw.get("approvals", {}).get("ttl_seconds", 120.0)),
        respond_max_tokens=int(raw.get("ooda", {}).get("respond_max_tokens", 700)),
        compose_max_tokens=int(raw.get("ooda", {}).get("compose_max_tokens", 200)),
        fact_min_similarity=float(raw.get("ooda", {}).get("fact_min_similarity", 0.19)),
        scheduler=raw.get("scheduler", {}),
        prompts=raw.get("prompts", {}),
    )
