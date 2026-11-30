"""Семантическая память: извлечение фактов → дедупликация → консолидация.

Пайплайн (выполняется ФОНОМ после каждого диалога, `asyncio.create_task`):

    диалог ──dешёвая LLM──► [факты] ──redact()──► нормализация
             ──► INSERT ... ON CONFLICT (user_id, fact_norm) DO UPDATE
                  (дедупликация на уровне БД, рост confidence, обновление last_seen)
             ──► периодическая консолидация: семантически близкие факты
                 склеиваются в один, старый помечается superseded_by.

Метаданные каждого факта: confidence, source, даты first/last_seen —
всё требуется по ТЗ и лежит в `memory_facts`.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

import asyncpg

from ..config import AppConfig
from ..llm.client import LLMClient
from ..logging_setup import metrics
from ..security import find_pii, redact

log = logging.getLogger(__name__)

_WS_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[а-яёa-z0-9]{3,}", re.I)
_PLAIN_RE = re.compile(r"[^\w\s]+")


def normalize_fact(fact: str) -> str:
    """Нормализация для ключа дедупликации: lowercase + схлопнутые пробелы."""
    return _WS_RE.sub(" ", fact.strip().lower())


def _plain(text: str) -> str:
    """Нормализация для сравнения реплик: регистр, ё, пунктуация, пробелы."""
    lowered = (text or "").lower().replace("ё", "е")
    return _WS_RE.sub(" ", _PLAIN_RE.sub(" ", lowered)).strip()


def _grounded_in(fact: str, message: str) -> bool:
    """Факт опирается на слова реплики: ловит выдумки и дословные копии.

    08.11: из реплики «Как меня зовут?» LLM выдумала факт «Ты называешься
    Иван» (conf 0.99) — и ассистент отвечала этим именем. У выдуманного
    факта с репликой нет ни одного общего слова; команда («Открой мне
    YouTube») совпадает с репликой целиком и тоже не является фактом.
    Оба случая отбрасываем, остальное — с опорой на текст реплики.
    """
    if _plain(fact) == _plain(message):
        return False                       # дословная копия реплики — не факт
    fact_words = set(_TOKEN_RE.findall((fact or "").lower()))
    if not fact_words:
        return False
    return bool(fact_words & set(_TOKEN_RE.findall((message or "").lower())))


def _facts_items(raw: Any) -> list[Any]:
    """Достать список фактов из ответа LLM, терпя обёртки формата.

    Локальная 3B-модель часто возвращает объект вместо обещанного массива:
    {"fact": ...} или {"facts": [...]} — раньше это молча давало 0 фактов
    и диалог «меня зовут Саша» не попадал в память.
    """
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("facts", "items", "факты"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        if "fact" in raw:
            return [raw]
    return []


@dataclass
class ExtractedFact:
    """Факт, извлечённый LLM из диалога."""

    fact: str
    subject: str = "user"
    confidence: float = 0.5

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExtractedFact | None:
        fact = str(raw.get("fact", "")).strip()
        if not fact:
            return None
        try:
            conf = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
        except (TypeError, ValueError):
            conf = 0.5
        return cls(fact=fact, subject=str(raw.get("subject", "user")), confidence=conf)


class FactStore:
    """Хранилище долговременных фактов (memory_facts)."""

    def __init__(self, cfg: AppConfig, llm: LLMClient, pool: asyncpg.Pool) -> None:
        self.cfg = cfg
        self.llm = llm
        self.pool = pool

    # -- извлечение (фон) --------------------------------------------------

    async def extract_from_dialog(self, dialog: str, *, source: str = "dialog") -> list[ExtractedFact]:
        """Извлечь факты дешёвой LLM. Никогда не бросает исключение (фон)."""
        clean = redact(dialog)
        if not clean.strip():
            return []
        try:
            raw = await self.llm.chat_json(
                self.cfg.prompt("fact_extraction"),
                f"Диалог:\n{clean}",
                temperature=0.0,
            )
        except Exception:  # noqa: BLE001 — фоновая задача не должна ронять агента
            log.exception("Ошибка извлечения фактов")
            metrics.incr("memory.fact_extraction_errors")
            return []

        items = [i for i in _facts_items(raw) if isinstance(i, dict)]
        # Модель часто не ставит confidence: без оценки факт молча отсекался
        # бы порогом (имя пользователя терялось именно так) — ставим сам
        # порог: он проходит фильтр «>=» и честно означает «оценки нет»
        items = [
            dict(i, confidence=self.cfg.fact_confidence_threshold)
            if "confidence" not in i else i
            for i in items
        ]
        raw_count = len(items)
        facts = [f for f in (ExtractedFact.from_dict(i) for i in items) if f]
        facts = [f for f in facts if f.confidence >= self.cfg.fact_confidence_threshold]
        # Двойная защита: даже если LLM вернула PII — вычищаем
        facts = [f for f in facts if not find_pii(f.fact)]
        # Анти-галлюцинация: без опоры на слова реплики факт не сохраняем
        grounded = [f for f in facts if _grounded_in(f.fact, clean)]
        if len(grounded) != len(facts):
            dropped = len(facts) - len(grounded)
            log.warning(
                "Факты без опоры на реплику отброшены: %d (выдумка или копия)", dropped,
            )
            metrics.incr("memory.facts_ungrounded", dropped)
        facts = grounded
        # Наблюдаемость: раньше молчаливая потеря (кривая обёртка JSON,
        # confidence ниже порога) была неотличима от «фактов нет»
        if raw_count and not facts:
            log.warning(
                "Факты отсеяны: извлечено %d, осталось 0 (порог %.2f)",
                raw_count, self.cfg.fact_confidence_threshold,
            )
        elif raw_count:
            log.info("Извлечено фактов: %d, после фильтров: %d", raw_count, len(facts))
        metrics.incr("memory.facts_extracted", len(facts))
        return facts

    # -- хранение + дедупликация ------------------------------------------

    async def store(self, facts: list[ExtractedFact], user_id: int, *, source: str = "dialog", should_continue: Callable[[], bool] | None = None) -> int:
        """Сохранить факты с дедупликацией: конфликт по (user_id, fact_norm)
        обновляет существующую запись вместо создания дубликата."""
        saved = 0
        for f in facts:
            if should_continue is not None and not should_continue():
                break
            norm = normalize_fact(f.fact)
            try:
                embedding = await self.llm.embed_one(f.fact)
            except Exception:
                # A relational fact must survive an unavailable vector encoder.
                log.warning('Эмбеддинги недоступны: факт сохранится без вектора')
                embedding = None
            if should_continue is not None and not should_continue():
                break
            row = await self.pool.fetchrow(
                """
                INSERT INTO memory_facts (user_id, subject, fact, fact_norm, embedding,
                                          confidence, source, last_seen_at)
                VALUES ($1, $2, $3, $4, $5::vector, $6, $7, now())
                ON CONFLICT (user_id, fact_norm) DO UPDATE SET
                    last_seen_at = now(),
                    times_seen = memory_facts.times_seen + 1,
                    -- факт подтверждён повторно: confidence растёт (cap 0.99)
                    confidence = LEAST(0.99, memory_facts.confidence + 0.1)
                RETURNING (xmax = 0) AS inserted
                """,
                user_id, f.subject, redact(f.fact), norm,
                json.dumps(embedding) if embedding else None, f.confidence, source,
            )
            if row["inserted"]:
                saved += 1
                metrics.incr("memory.facts_new")
            else:
                metrics.incr("memory.facts_deduped")
        log.info("Сохранено фактов: %d новых, %d дедуплицировано", saved, len(facts) - saved)
        return saved

    # -- консолидация ------------------------------------------------------

    async def consolidate(self, user_id: int) -> int:
        """Склеить семантически близкие факты.

        Алгоритм (дешёвый, без LLM на каждый шаг):
        1. кандидаты по trgm-похожести (дешёвый реляционный фильтр в SQL);
        2. среди кандидатов — cosine-similarity >= порога => дубликат;
        3. оставшийся факт поглощает старый: обновляем текст/subject,
           старый получает superseded_by (история сохраняется).
        """
        rows = await self.pool.fetch(
            """
            SELECT a.id AS aid, b.id AS bid,
                   1 - (a.embedding <=> b.embedding) AS sim,
                   a.confidence AS a_conf, b.confidence AS b_conf,
                   a.fact AS a_fact, b.fact AS b_fact, a.subject AS a_subject
            FROM memory_facts a
            JOIN memory_facts b
              ON a.user_id = b.user_id AND a.id < b.id
             AND b.superseded_by IS NULL AND a.superseded_by IS NULL
            WHERE a.user_id = $1
              AND (a.fact_norm % b.fact_norm OR similarity(a.fact_norm, b.fact_norm) > 0.35)
              AND 1 - (a.embedding <=> b.embedding) >= $2
            LIMIT 200
            """,
            user_id, self.cfg.consolidation_similarity,
        )
        merged = 0
        for r in rows:
            # Поглощаем более слабый факт: сильный выигрывает
            keep_id, drop_id = ((r["aid"], r["bid"]) if r["a_conf"] >= r["b_conf"]
                                else (r["bid"], r["aid"]))
            if keep_id == drop_id:
                continue
            # Конфликт уникальности не возникает: текст выжившего не меняется,
            # мы лишь перенаправляем ссылку и обновляем метаданные.
            done = await self.pool.execute(
                """
                UPDATE memory_facts
                   SET superseded_by = $2,
                       times_seen = times_seen + 1,
                       confidence = LEAST(0.99, confidence + 0.05)
                 WHERE id = $1 AND superseded_by IS NULL
                """,
                drop_id, keep_id,
            )
            if done == "UPDATE 1":
                merged += 1
        if merged:
            metrics.incr("memory.facts_consolidated", merged)
            log.info("Консолидация фактов user=%d: склеено %d", user_id, merged)
        return merged

    # -- поиск (используется RAG-модулем) ----------------------------------

    async def recent(self, user_id: int, *, limit: int = 5, min_confidence: float = 0.55) -> list[dict[str, Any]]:
        """Relational fallback: facts remain readable without an encoder."""
        rows = await self.pool.fetch('''SELECT id,subject,fact,confidence,source,last_seen_at
            FROM memory_facts WHERE user_id=$1 AND superseded_by IS NULL AND confidence >= $2
            ORDER BY confidence DESC,last_seen_at DESC,id DESC LIMIT $3''', user_id, min_confidence, limit)
        return [dict(row) for row in rows]

    async def search(
        self, query_embedding: list[float], user_id: int, *, limit: int = 5, min_confidence: float = 0.4
    ) -> list[dict[str, Any]]:
        """Векторный поиск фактов с реляционным фильтром (confidence, user)."""
        rows = await self.pool.fetch(
            """
            SELECT id, subject, fact, confidence, source, last_seen_at,
                   1 - (embedding <=> $1::vector) AS similarity
            FROM memory_facts
            WHERE user_id = $2 AND embedding IS NOT NULL
              AND confidence >= $3 AND superseded_by IS NULL
            ORDER BY embedding <=> $1::vector
            LIMIT $4
            """,
            json.dumps(query_embedding), user_id, min_confidence, limit,
        )
        return [dict(r) for r in rows]
