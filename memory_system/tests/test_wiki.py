# -*- coding: utf-8 -*-
"""Тесты WikiStore: нормализованный дедуп (08.11 — «Саша» попадала 6 раз)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory_system.storage.wiki import WikiStore  # noqa: E402


def test_duplicate_facts_not_stored(tmp_path):
    store = WikiStore(tmp_path / "wiki.json")
    first = store.add_fact("Саша", source="dialogue")
    second = store.add_fact("саша!", source="dialogue")
    third = store.add_fact("  САША  ", source="manual")
    assert first == second == third
    assert store.count == 1


def test_distinct_facts_stored(tmp_path):
    store = WikiStore(tmp_path / "wiki.json")
    store.add_fact("Саша", source="dialogue")
    store.add_fact("19 лет", source="dialogue")
    assert store.count == 2


def test_persist_roundtrip(tmp_path):
    path = tmp_path / "wiki.json"
    store = WikiStore(path)
    store.add_fact("Имя: mvrtinc", source="dialogue")
    store.add_fact("Имя: mvrtinc", source="dialogue")

    reloaded = WikiStore(path)
    assert reloaded.count == 1
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data[0]["text"] == "Имя: mvrtinc"
