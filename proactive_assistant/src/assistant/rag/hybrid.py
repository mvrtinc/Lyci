"""RAG: эмбеддинги документов и гибридный поиск.

Гибрид = векторный ранг (`<=>`, смысл) + полнотекстовый ts_rank (точные
слова/имена) + реляционная фильтрация JSONB (дата, автор, проект) — В ОДНОМ
запросе. Финальное слияние — RRF (Reciprocal Rank Fusion): простая, но
доказанно эффективная схема, не требующая нормировки скоров двух ранкеров.

Документы можно добавлять до переэмбеддинга (embedding NULL) — тогда они
учтутся только в текстовом ранге и попадут в вектор при `reembed_missing()`.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from ..db import jsonb
from ..llm.client import LLMClient
from ..logging_setup import metrics
from ..security import redact

log = logging.getLogger(__name__)

RRF_K = 60  # константа RRF (из статьи Cormack et al.): сглаживание вклада топов


@dataclass
class SearchHit:
    """Результат гибридного поиска."""

    id: int
    title: str
    content: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)
    vec_rank: int | None = None
    fts_rank: int | None = None


class DocumentStore:
    """Хранилище документов + гибридный поиск."""

    def __init__(self, llm: LLMClient, pool: asyncpg.Pool) -> None:
        self.llm = llm
        self.pool = pool

    # -- запись ------------------------------------------------------------

    async def add(
        self,
        user_id: int,
        title: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        *,
        embed_now: bool = True,
    ) -> int:
        """Добавить документ (с опциональным отложенным эмбеддингом)."""
        clean_content = redact(content)
        embedding = await self.llm.embed_one(f"{title}\n{clean_content}") if embed_now else None
        row = await self.pool.fetchrow(
            """
            INSERT INTO documents (user_id, title, content, embedding, metadata)
            VALUES ($1, $2, $3, $4::vector, $5)
            RETURNING id
            """,
            user_id, title, clean_content,
            json.dumps(embedding) if embedding else None,
            json.dumps(metadata or {}),
        )
        metrics.incr("rag.docs_added")
        return int(row["id"])

    async def reembed_missing(self, *, batch_size: int = 32) -> int:
        """Доэмбеддить документы с NULL embedding (фоновая задача)."""
        rows = await self.pool.fetch(
            "SELECT id, title, content FROM documents WHERE embedding IS NULL LIMIT $1",
            batch_size,
        )
        if not rows:
            return 0
        texts = [f"{r['title']}\n{r['content']}" for r in rows]
        vectors = await self.llm.embed(texts)
        for r, vec in zip(rows, vectors):
            await self.pool.execute(
                "UPDATE documents SET embedding = $2::vector, updated_at = now() WHERE id = $1",
                r["id"], json.dumps(vec),
            )
        metrics.incr("rag.docs_embedded", len(rows))
        return len(rows)

    # -- гибридный поиск ---------------------------------------------------

    async def hybrid_search(
        self,
        query: str,
        user_id: int,
        *,
        limit: int = 5,
        metadata_filter: dict[str, Any] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[SearchHit]:
        """Один запрос = векторный ранг + текстовый ранг + JSONB-фильтры.

        metadata_filter: {"project": "lyci", "author": "anna"} — точное
        совпадение ключей metadata (оператор `@>`).
        """
        query_vec = await self.llm.embed_one(query)
        rows = await self.pool.fetch(
            _HYBRID_SQL,
            json.dumps(query_vec),          # $1 вектор запроса
            query,                          # $2 текст запроса для ts_query
            user_id,                        # $3 мультитенантность
            json.dumps(metadata_filter or {}),  # $4 JSONB @> (asyncpg требует строку)
            date_from,                      # $5 нижняя граница даты
            date_to,                        # $6 верхняя граница даты
            limit,                          # $7 размер выдачи
        )
        metrics.incr("rag.searches")
        return [
            SearchHit(
                id=r["id"], title=r["title"], content=r["content"],
                score=float(r["score"]), metadata=jsonb(r["metadata"]),
                vec_rank=r["vec_rank"], fts_rank=r["fts_rank"],
            )
            for r in rows
        ]


# SQL гибридного поиска.
# - встроенные CTE для двух ранжирований (top-N отдельно, чтобы не грузить все строки);
# - RRF: score = Σ 1/(k + rank) по обоим спискам;
# - фильтры (user, metadata @>, даты) применяются ОДНОВРЕМЕННО к обоим CTE,
#   т.е. векторный поиск не выдаёт результатов вне фильтра.
_HYBRID_SQL = """
WITH filtered AS (
    SELECT id, title, content, metadata
    FROM documents
    WHERE user_id = $3
      AND ($4::jsonb = '{}'::jsonb OR metadata @> $4::jsonb)
      AND ($5::timestamptz IS NULL OR created_at >= $5::timestamptz)
      AND ($6::timestamptz IS NULL OR created_at <= $6::timestamptz)
),
vec AS (
    SELECT f.id, row_number() OVER (ORDER BY d.embedding <=> $1::vector) AS rnk
    FROM filtered f
    JOIN documents d ON d.id = f.id
    WHERE d.embedding IS NOT NULL
    ORDER BY d.embedding <=> $1::vector
    LIMIT 50
),
fts AS (
    SELECT f.id, row_number() OVER (ORDER BY ts_rank_cd(d.content_tsv, q) DESC) AS rnk
    FROM filtered f
    JOIN documents d ON d.id = f.id,
         plainto_tsquery('russian', $2) q
    WHERE d.content_tsv @@ q
    ORDER BY ts_rank_cd(d.content_tsv, q) DESC
    LIMIT 50
)
SELECT f.id, f.title, f.content, f.metadata,
       (COALESCE(1.0 / (%s + vec.rnk), 0) + COALESCE(1.0 / (%s + fts.rnk), 0)) AS score,
       vec.rnk AS vec_rank, fts.rnk AS fts_rank
FROM filtered f
LEFT JOIN vec  ON vec.id  = f.id
LEFT JOIN fts  ON fts.id  = f.id
WHERE vec.id IS NOT NULL OR fts.id IS NOT NULL
ORDER BY score DESC
LIMIT $7
""" % (RRF_K, RRF_K)
