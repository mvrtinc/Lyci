"""Тесты конфигурации и JSON-парсинга ответов LLM."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.config import load_config  # noqa: E402
from assistant.llm.client import extract_json  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class TestConfig:
    def test_loads_all_sections(self):
        cfg = load_config(ROOT / "config" / "settings.yaml")
        # основная LLM — облачный Gemini, резерв — локальный llama-server
        assert cfg.llm_main.provider == "openai"
        assert cfg.llm_main.api_key_env == "GEMINI_API_KEY"
        assert cfg.llm_fallback is not None
        assert cfg.llm_fallback.base_url.startswith("http://127.0.0.1")
        assert cfg.embedding.provider == "local"
        assert cfg.embedding.dimensions == 384
        assert cfg.llm_main.model != cfg.embedding.model  # LLM ≠ embedding-модель
        assert cfg.daily_proactive_budget == 3
        assert cfg.autonomy_level in (2, 3)  # рабочий диапазон продукта
        # второй вызов (результат действия в ответе) — короткий
        assert 0 < cfg.compose_max_tokens <= 300
        assert cfg.respond_max_tokens >= cfg.compose_max_tokens
        # облако уходит в фолбэк быстрее, чем отвечает локальная модель
        assert cfg.llm_main.timeout_s < cfg.llm_fallback.timeout_s

    def test_prompts_present_and_not_hardcoded_in_code(self):
        cfg = load_config(ROOT / "config" / "settings.yaml")
        for name in ("respond", "fact_extraction", "episode_summary"):
            assert cfg.prompt(name).strip(), f"промпт '{name}' пуст"

    def test_missing_prompt_raises(self):
        cfg = load_config(ROOT / "config" / "settings.yaml")
        with pytest.raises(KeyError):
            cfg.prompt("nonexistent")

    def test_api_key_from_env(self, monkeypatch):
        monkeypatch.setenv("TEST_KEY_XYZ", "secret")
        cfg = load_config(ROOT / "config" / "settings.yaml")
        object.__setattr__(cfg.llm_main, "api_key_env", "TEST_KEY_XYZ")
        assert cfg.llm_main.api_key == "secret"

    def test_api_key_missing_raises(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "")
        monkeypatch.setattr(os, "environ", dict(os.environ))
        cfg = load_config(ROOT / "config" / "settings.yaml")
        # переключаем тестовый конфиг на провайдер с обязательным ключом
        object.__setattr__(cfg.llm_main, "api_key_env", "MISSING_KEY_XYZ")
        with pytest.raises(RuntimeError, match="MISSING_KEY_XYZ"):
            _ = cfg.llm_main.api_key


class TestExtractJson:
    def test_plain_json(self):
        assert extract_json('{"a": 1}') == {"a": 1}

    def test_fenced_json(self):
        text = 'Вот ответ:\n```json\n{"mode": "silent"}\n```\nГотово.'
        assert extract_json(text) == {"mode": "silent"}

    def test_array(self):
        assert extract_json('[{"fact": "x"}]') == [{"fact": "x"}]

    def test_no_json_raises(self):
        with pytest.raises(ValueError, match="JSON"):
            extract_json("просто текст без данных")

    def test_embedded_json_in_prose(self):
        text = 'Ответ модели: {"a": [1,2]} — это всё.'
        assert extract_json(text) == {"a": [1, 2]}

    def test_roundtrip_unicode(self):
        obj = {"факт": "Люси любит XTTS"}
        assert extract_json(json.dumps(obj, ensure_ascii=False)) == obj
