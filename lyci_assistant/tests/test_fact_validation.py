# -*- coding: utf-8 -*-
"""Тесты фильтра мусорных фактов и нормализованного дедупа (08.11).

Фоновое извлечение складывало в память артефакты промпта («Строка ответа»,
«Каждый факт извлечен из диалога:») и дубли («Саша» ×6 в wiki.json).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.fact_validation import is_valid_user_fact, normalize_fact  # noqa: E402


class TestIsValidUserFact:
    def test_real_fact_accepted(self):
        assert is_valid_user_fact("Пользователь любит путешествовать")
        assert is_valid_user_fact("Имя: mvrtinc")

    def test_prompt_artifacts_rejected(self):
        # Артефакты из wiki.json (слабая LLM вернула служебные строки)
        for junk in (
            "Строка ответа",
            "Строка ответа пустая",
            "Строка ответа пустая.",
            "Строка",
            "Каждый факт извлечен из диалога:",
        ):
            assert not is_valid_user_fact(junk), junk

    def test_assistant_name_rejected(self):
        # Имя ассистента — не факт о пользователе
        for junk in ("Люси", "Люси:", "Пользователь: Люси", "Имя: Люси"):
            assert not is_valid_user_fact(junk), junk

    def test_too_short_rejected(self):
        assert not is_valid_user_fact("ok")
        assert not is_valid_user_fact("  ")


class TestNormalizeFact:
    def test_case_punctuation_spacing(self):
        assert normalize_fact("  Саша!  ") == normalize_fact("саша")
        assert normalize_fact("19 лет.") == normalize_fact("19 лет")

    def test_yo_normalized(self):
        assert normalize_fact("ещё раз") == normalize_fact("еще раз")

    def test_different_facts_distinct(self):
        assert normalize_fact("Саша") != normalize_fact("19 лет")
