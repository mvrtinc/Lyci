"""Smoke-тест SQL-схемы: все таблицы/индексы по ТЗ на месте, без сервера БД."""
from __future__ import annotations

from pathlib import Path

SCHEMA = (Path(__file__).resolve().parents[1] / "db" / "schema.sql").read_text(encoding="utf-8")


def _table(name: str) -> str:
    return f"CREATE TABLE IF NOT EXISTS {name} ("


def test_required_tables():
    for table in ("users", "documents", "memory_facts", "episodes",
                  "goals", "actions_log", "hitl_requests"):
        assert _table(table) in SCHEMA, f"нет таблицы {table}"


def test_vector_type_and_hnsw():
    # размер вектора параметризован (1536 по умолчанию / vec_dim из env)
    assert "VECTOR(:vec_dim)" in SCHEMA
    assert r"\set vec_dim 1536" in SCHEMA
    # HNSW-индекс обязателен по ТЗ; совпадение метрики и оператора обязательно
    assert "USING hnsw" in SCHEMA
    assert "vector_cosine_ops" in SCHEMA  # <-> <=> требует cosine-операторов


def test_goal_status_check():
    assert "('pending', 'in_progress', 'blocked', 'done')" in SCHEMA


def test_actions_log_is_proactive_flag():
    # дневной бюджет считается по этому флагу
    assert "is_proactive    BOOLEAN NOT NULL DEFAULT FALSE" in SCHEMA


def test_fts_support():
    # реляционная часть гибридного поиска
    assert "TSVECTOR" in SCHEMA and "content_tsv" in SCHEMA


def test_multitenant_keys():
    # каждая доменная таблица имеет user_id (мультитенантность)
    for table in ("documents", "memory_facts", "episodes", "goals", "actions_log"):
        idx = SCHEMA.index(_table(table))
        chunk = SCHEMA[idx: idx + 600]
        assert "user_id" in chunk, f"в {table} нет user_id"
