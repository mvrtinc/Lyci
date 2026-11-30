"""Тесты модуля памяти: извлечение, нормализация, дедупликация, PII-защита."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistant.memory.facts import ExtractedFact, FactStore, normalize_fact  # noqa: E402
from assistant.memory.short_term import ShortTermMemory  # noqa: E402
from conftest import FakeLLM, FakePool, make_cfg  # noqa: E402

cfg = make_cfg(fact_confidence_threshold=0.55)


class TestNormalizeFact:
    def test_case_and_whitespace(self):
        assert normalize_fact("  Люси   любит  XTTS ") == "люси любит xtts"

    def test_idempotent(self):
        a = normalize_fact("Проект ЛЮСИ  версия 1")
        assert normalize_fact(a) == a


class TestExtractFromDialog:
    @pytest.mark.asyncio
    async def test_extracts_high_confidence_only(self):
        llm = FakeLLM(chat_json=[
            {"fact": "Пользователь пишет на Python", "subject": "user", "confidence": 0.9},
            {"fact": "Случайная мысль", "subject": "user", "confidence": 0.2},
            {"fact": "", "subject": "user", "confidence": 0.9},
        ])
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("Я пишу на Python уже 10 лет")
        assert [f.fact for f in facts] == ["Пользователь пишет на Python"]
        assert facts[0].confidence == 0.9

    @pytest.mark.asyncio
    async def test_llm_error_returns_empty(self):
        llm = FakeLLM(chat_json=RuntimeError("API down"))
        store = FactStore(cfg, llm, FakePool())
        assert await store.extract_from_dialog("привет") == []

    @pytest.mark.asyncio
    async def test_pii_facts_filtered(self):
        llm = FakeLLM(chat_json=[
            {"fact": "пароль пользователя qwerty123", "subject": "user", "confidence": 0.95},
        ])
        store = FactStore(cfg, llm, FakePool())
        assert await store.extract_from_dialog("мой пароль qwerty123") == []

    @pytest.mark.asyncio
    async def test_empty_dialog_no_llm_call(self):
        llm = FakeLLM(chat_json=[])
        store = FactStore(cfg, llm, FakePool())
        assert await store.extract_from_dialog("   ") == []
        assert llm.chat_calls == []

    @pytest.mark.asyncio
    async def test_wrapped_json_object_extracted(self):
        """3B-модель возвращает объект вместо массива — факты не должны теряться."""
        llm = FakeLLM(chat_json={"facts": [
            {"fact": "Пользователя зовут Саша", "subject": "user", "confidence": 0.9},
        ]})
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("Меня зовут Саша, мне 19")
        assert [f.fact for f in facts] == ["Пользователя зовут Саша"]

    @pytest.mark.asyncio
    async def test_singular_fact_object_extracted(self):
        llm = FakeLLM(chat_json={"fact": "Пользователь — разработчик", "confidence": 0.8})
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("я твой разработчик")
        assert [f.fact for f in facts] == ["Пользователь — разработчик"]

    @pytest.mark.asyncio
    async def test_missing_confidence_not_dropped(self):
        """Модель не поставила confidence — факт не должен отсеяться молча
        (имя пользователя терялось именно на пороге 0.55)."""
        llm = FakeLLM(chat_json=[{"fact": "Пользователя зовут Саша", "subject": "user"}])
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("Меня зовут Саша")
        assert len(facts) == 1
        assert facts[0].confidence == cfg.fact_confidence_threshold

    @pytest.mark.asyncio
    async def test_non_dict_items_filtered(self):
        llm = FakeLLM(chat_json=["просто строка", {"fact": "нормальный факт", "confidence": 0.9}])
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("запомни нормальный факт из диалога")
        assert [f.fact for f in facts] == ["нормальный факт"]

    @pytest.mark.asyncio
    async def test_ungrounded_hallucination_dropped(self):
        """08.11: «Как меня зовут?» → выдуманное «Ты называешься Иван» (conf 0.99)."""
        llm = FakeLLM(chat_json=[
            {"fact": "Ты называешься Иван", "confidence": 0.99},
            {"fact": "Пользователя зовут Саша", "confidence": 0.9},
        ])
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("Как меня зовут?")
        assert [f.fact for f in facts] == ["Пользователя зовут Саша"]

    @pytest.mark.asyncio
    async def test_verbatim_command_not_a_fact(self):
        """Копия команды («Открой мне YouTube») — не факт о пользователе."""
        llm = FakeLLM(chat_json=[{"fact": "Открой мне YouTube", "confidence": 0.99}])
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("Открой мне Youtube")
        assert facts == []

    @pytest.mark.asyncio
    async def test_greeting_noise_dropped(self):
        llm = FakeLLM(chat_json=[
            {"fact": "Приветствие было произнесено", "confidence": 0.99},
        ])
        store = FactStore(cfg, llm, FakePool())
        facts = await store.extract_from_dialog("Привет! как дела?")
        assert facts == []


class TestFactStore:
    @pytest.mark.asyncio
    async def test_store_inserts_with_dedup_query(self):
        llm = FakeLLM()
        pool = FakePool()
        pool.rows["INSERT INTO memory_facts"] = {"inserted": True}
        store = FactStore(cfg, llm, pool)
        saved = await store.store([ExtractedFact("Люси использует XTTS", confidence=0.9)], user_id=1)
        assert saved == 1
        # дедупликация — ON CONFLICT (user_id, fact_norm)
        query, args = pool.queries[0]
        assert "ON CONFLICT (user_id, fact_norm)" in query
        assert "xtts" in args[3]  # fact_norm нормализован

    @pytest.mark.asyncio
    async def test_store_counts_dedup(self):
        llm = FakeLLM()
        pool = FakePool()
        pool.rows["INSERT INTO memory_facts"] = {"inserted": False}
        store = FactStore(cfg, llm, pool)
        saved = await store.store([ExtractedFact("повтор")], user_id=1)
        assert saved == 0  # существующий факт обновлён, а не продублирован


class TestShortTerm:
    def test_window_slides(self):
        st = ShortTermMemory(window=3)
        for i in range(5):
            st.add("user", f"msg{i}")
        assert len(st) == 3
        assert st.as_text().endswith("msg4")

    def test_clear(self):
        st = ShortTermMemory()
        st.add("assistant", "ok")
        st.clear()
        assert len(st) == 0
