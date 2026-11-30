-- =============================================================================
-- Схема БД автономного ассистента: PostgreSQL 15+ / pgvector
-- Применение:  psql "$DATABASE_URL" -f db/schema.sql
-- Размер вектора (по умолчанию 1536 под text-embedding-3-small):
--   для локальных моделей (multilingual-e5=1024, MiniLM=384):
--   psql -v vec_dim=384 "$DATABASE_URL" -f db/schema.sql
-- Все таблицы мультитенантны: бизнес-ключ всегда (user_id, ...).
-- =============================================================================

\if :{?vec_dim}
\else
\set vec_dim 1536
\endif

CREATE EXTENSION IF NOT EXISTS vector;      -- pgvector: векторный поиск
CREATE EXTENSION IF NOT EXISTS pg_trgm;     -- trgm: fuzzy-дедупликация фактов

-- -----------------------------------------------------------------------------
-- 1. users — пользователи (мультитенантность)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id              BIGSERIAL PRIMARY KEY,
    external_id     TEXT UNIQUE,                          -- ID во внешней системе (Telegram, GUI-клиент)
    name            TEXT NOT NULL DEFAULT '',
    locale          TEXT NOT NULL DEFAULT 'ru',
    autonomy_level  SMALLINT NOT NULL DEFAULT 2           -- уровень автономии L0..L4
                    CHECK (autonomy_level BETWEEN 0 AND 4),
    timezone        TEXT NOT NULL DEFAULT 'Europe/Moscow',
    settings        JSONB NOT NULL DEFAULT '{}',          -- произвольные настройки
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- 2. documents — документы для RAG (гибридный поиск)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title           TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL,
    embedding       VECTOR(:vec_dim),                   -- NULL допустим: документ можно добавить до переэмбеддинга
    metadata        JSONB NOT NULL DEFAULT '{}',          -- {"project": ..., "author": ..., "source": ...}
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    content_tsv     TSVECTOR GENERATED ALWAYS AS (
                        to_tsvector('russian', coalesce(title, '') || ' ' || content)
                    ) STORED                              -- полнотекстовый компонент гибридного поиска
);

-- HNSW: лучший индекс для pgvector на порядок быстрее IVFFlat при ~same recall.
-- Эквивалентность метрики и оператора ОБЯЗАТЕЛЬНА: vector_cosine_ops ↔ `<=>`.
CREATE INDEX IF NOT EXISTS idx_documents_embedding_hnsw
    ON documents USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS idx_documents_user        ON documents (user_id);
CREATE INDEX IF NOT EXISTS idx_documents_metadata    ON documents USING gin (metadata jsonb_path_ops);
CREATE INDEX IF NOT EXISTS idx_documents_content_tsv ON documents USING gin (content_tsv);

-- -----------------------------------------------------------------------------
-- 3. memory_facts — семантическая память: факты о пользователе/проектах
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS memory_facts (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject         TEXT NOT NULL DEFAULT 'user',         -- 'user' | 'project:<name>' | 'preference' ...
    fact            TEXT NOT NULL,                        -- нормализованный факт одной строкой
    fact_norm       TEXT NOT NULL,                        -- lowercase + схлопнутые пробелы: ключ дедупликации
    embedding       VECTOR(:vec_dim),
    confidence      REAL NOT NULL DEFAULT 0.5
                    CHECK (confidence >= 0 AND confidence <= 1),
    source          TEXT NOT NULL DEFAULT 'dialog',       -- 'dialog' | 'document' | 'tool' | 'manual'
    metadata        JSONB NOT NULL DEFAULT '{}',
    times_seen      INT NOT NULL DEFAULT 1,               -- счётчик подтверждений (рост confidence)
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    superseded_by   BIGINT REFERENCES memory_facts(id) ON DELETE SET NULL, -- история консолидации
    UNIQUE (user_id, fact_norm)                           -- дедупликация на уровне БД (1-я линия)
);

CREATE INDEX IF NOT EXISTS idx_memory_facts_embedding_hnsw
    ON memory_facts USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_memory_facts_user    ON memory_facts (user_id);
CREATE INDEX IF NOT EXISTS idx_memory_facts_subject ON memory_facts (user_id, subject);
CREATE INDEX IF NOT EXISTS idx_memory_facts_trgm    ON memory_facts USING gin (fact_norm gin_trgm_ops);

-- -----------------------------------------------------------------------------
-- 4. episodes — эпизодическая память: выжимки диалогов и события
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS episodes (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    summary         TEXT NOT NULL,                        -- выжимка диалога/события (LLM)
    kind            TEXT NOT NULL DEFAULT 'dialog'        -- 'dialog' | 'event' | 'digest'
                    CHECK (kind IN ('dialog', 'event', 'digest')),
    importance      REAL NOT NULL DEFAULT 0.5
                    CHECK (importance >= 0 AND importance <= 1),
    embedding       VECTOR(:vec_dim),
    metadata        JSONB NOT NULL DEFAULT '{}',          -- {"goal_ids": [...], "duration_s": ...}
    happened_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_episodes_embedding_hnsw
    ON episodes USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_episodes_user_time ON episodes (user_id, happened_at DESC);

-- -----------------------------------------------------------------------------
-- 5. goals — реестр целей и незавершенных задач
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS goals (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title           TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'in_progress', 'blocked', 'done')),
    priority        SMALLINT NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5), -- 1 = высший
    context         TEXT NOT NULL DEFAULT '',             -- зачем цель существует
    blockers        JSONB NOT NULL DEFAULT '[]',          -- ["ждём ответ от X"]
    next_actions    JSONB NOT NULL DEFAULT '[]',          -- ["открыть PR", "сверить тесты"]
    metadata        JSONB NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_touched    TIMESTAMPTZ NOT NULL DEFAULT now(),   -- staleness-скан: простаивает N дней
    completed_at    TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_goals_user_status ON goals (user_id, status);
CREATE INDEX IF NOT EXISTS idx_goals_staleness   ON goals (last_touched);

-- -----------------------------------------------------------------------------
-- 6. actions_log — аудит ВСЕХ действий агента (обязателен для безопасности)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS actions_log (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    goal_id         BIGINT REFERENCES goals(id) ON DELETE SET NULL,
    mode            TEXT NOT NULL                         -- 'silent' | 'do_and_notify' | 'ask' | 'defer'
                    CHECK (mode IN ('silent', 'do_and_notify', 'ask', 'defer')),
    action_type     TEXT NOT NULL,                        -- имя tool / 'proactive_notify' / 'answer'
    params          JSONB NOT NULL DEFAULT '{}',
    result          JSONB NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'started'
                    CHECK (status IN ('started', 'succeeded', 'failed', 'rejected', 'approved')),
    error           TEXT,
    is_proactive    BOOLEAN NOT NULL DEFAULT FALSE,       -- попадает ли в дневной бюджет
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_actions_log_user_time ON actions_log (user_id, created_at DESC);
-- Бюджет проактивности: "сколько проактивных действий сегодня" — дешёвый индексный счётчик
CREATE INDEX IF NOT EXISTS idx_actions_log_budget
    ON actions_log (user_id, created_at) WHERE is_proactive;

-- -----------------------------------------------------------------------------
-- 7. hitl_requests — очередь Human-in-the-Loop (режим "ask")
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS hitl_requests (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    action_type     TEXT NOT NULL,
    params          JSONB NOT NULL DEFAULT '{}',
    reason          TEXT NOT NULL DEFAULT '',             -- почему действие сочтено рискованным
    action_hash     TEXT,
    expires_at      TIMESTAMPTZ,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ,
    resolved_by     TEXT                                  -- кто принял решение
);

CREATE INDEX IF NOT EXISTS idx_hitl_pending ON hitl_requests (user_id) WHERE status = 'pending';
