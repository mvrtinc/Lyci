"""Read facade for dialogue, episodic recall and durable relational facts.

Existing stores remain authoritative. No migration or write is performed by a
read, and shadow comparisons contain counts/IDs rather than private content.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import math
import re
from typing import Callable

log = logging.getLogger(__name__)
MODES = ('legacy', 'shadow', 'unified')


def recent_recall(query: str) -> bool:
    text = ' '.join(query.casefold().replace('ё', 'е').split())
    return any(part in text for part in ('о чем мы говорили', 'о чем говорили', 'что мы делали',
        'в прошлый раз', 'последний разговор', 'недавно обсуждали', 'прошлой бесед'))


def episodic_query(query: str) -> bool:
    """Short social acknowledgements carry no topic for semantic recall."""
    text = ' '.join(re.findall(r'\w+', query.casefold().replace('ё', 'е')))
    return bool(text) and text not in {
        'привет', 'приветик', 'здравствуй', 'здравствуйте', 'доброе утро',
        'добрый день', 'добрый вечер', 'спасибо', 'благодарю', 'ок', 'окей',
        'хорошо', 'понятно', 'да', 'нет', 'пока', 'до свидания',
    }


def _select(rows, text_key, *, similarity=None, confidence=None, limit=5):
    result, seen = [], set()
    for raw in rows or []:
        item = dict(raw)
        text = str(item.get(text_key) or '').strip()
        if not text:
            continue
        try:
            score = float(item.get('similarity', 1.0))
            certainty = float(item.get('confidence', 1.0))
        except (ValueError, TypeError):
            continue
        if not math.isfinite(score) or not math.isfinite(certainty):
            continue
        if similarity is not None and score < similarity:
            continue
        if confidence is not None and certainty < confidence:
            continue
        if item.get('superseded_by') is not None:
            continue
        key = ' '.join(text.casefold().split())
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= limit:
            break
    return result


@dataclass
class MemoryContext:
    dialog: str
    facts: list[dict] = field(default_factory=list)
    episodes: list[dict] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    episode_method: str = 'none'
    fact_method: str = 'none'
    legacy_evidence: list[dict] = field(default_factory=list)

    def episodes_text(self, budget=600) -> str:
        lines, remaining = [], budget
        for episode in self.episodes:
            value = str(episode['summary']).strip()[:min(240, max(0, remaining - 3))]
            if not value:
                break
            lines.append('- ' + value)
            remaining -= len(value) + 3
        return '\n'.join(lines)

    def diagnostics(self) -> dict:
        return {'facts': len(self.facts), 'episodes': len(self.episodes),
                'fact_method': self.fact_method, 'episode_method': self.episode_method,
                'degraded': list(self.degraded)}


class ProactiveMemoryAdapter:
    """Adapt current PostgreSQL stores without replacing their data or writers."""
    def __init__(self, facts, episodes):
        self.facts = facts
        self.episodes = episodes

    def fact_search(self, embedding, user_id):
        return self.facts.search(embedding, user_id, limit=5)

    def fact_fallback(self, user_id, confidence):
        return self.facts.recent(user_id, limit=5, min_confidence=confidence)

    def episode_search(self, embedding, user_id):
        return self.episodes.search(embedding, user_id, limit=5)

    def episode_recent(self, user_id):
        return self.episodes.recent(user_id, limit=2)


class MemoryManager:
    def __init__(self, cfg, adapter: ProactiveMemoryAdapter, *, guard: Callable | None = None, legacy_adapter=None):
        if cfg.memory_read_mode not in MODES:
            raise ValueError('Неизвестный режим чтения памяти')
        self.cfg, self.adapter, self.guard = cfg, adapter, guard
        self.legacy_adapter = legacy_adapter

    def check(self):
        if self.guard is not None:
            self.guard()

    async def _read(self, function, context, name):
        self.check()
        try:
            rows = await function()
        except Exception:
            context.degraded.append(name)
            log.warning('Источник памяти недоступен: %s', name)
            rows = []
        self.check()
        return rows

    async def retrieve(self, query: str, user_id: int, dialog: str, embedding) -> MemoryContext:
        context = MemoryContext(dialog)
        adapter = self.adapter
        if query.strip() and adapter.facts is not None:
            if embedding:
                rows = await self._read(lambda: adapter.fact_search(embedding, user_id), context, 'facts.search')
                context.facts = _select(rows, 'fact', similarity=self.cfg.fact_min_similarity, confidence=self.cfg.fact_confidence_threshold)
                context.fact_method = 'semantic'
            if not embedding or 'facts.search' in context.degraded:
                if hasattr(adapter.facts, 'recent'):
                    rows = await self._read(lambda: adapter.fact_fallback(user_id, self.cfg.fact_confidence_threshold), context, 'facts.relational')
                    context.facts = _select(rows, 'fact', confidence=self.cfg.fact_confidence_threshold)
                    context.fact_method = 'relational_fallback'
        if episodic_query(query) and adapter.episodes is not None:
            if recent_recall(query):
                rows = await self._read(lambda: adapter.episode_recent(user_id), context, 'episodes.recent')
                context.episodes = _select(rows, 'summary', limit=2)
                context.episode_method = 'recent'
            if not context.episodes and embedding and hasattr(adapter.episodes, 'search'):
                rows = await self._read(lambda: adapter.episode_search(embedding, user_id), context, 'episodes.search')
                context.episodes = _select(rows, 'summary', similarity=self.cfg.episode_min_similarity, limit=3)
                context.episode_method = 'semantic'
            # Explicit temporal recall uses recency first. Other questions use
            # semantic recall; a greeting never receives unrelated recent rows.
        for table, rows in (('memory_facts', context.facts), ('episodes', context.episodes)):
            for item in rows:
                item['source_ref'] = f"postgres:{table}:{item.get('id', 'unknown')}"
                item['privacy'] = 'private'
        return context

    async def legacy(self, query, user_id, dialog, embedding):
        """Keep the former selection rules for rollback and shadow comparison."""
        context = MemoryContext(dialog)
        if embedding and self.adapter.facts is not None:
            rows = await self._read(lambda: self.adapter.fact_search(embedding, user_id), context, 'facts.search')
            context.facts = _select(rows, 'fact', similarity=self.cfg.fact_min_similarity)
        if not dialog.strip() and query and self.adapter.episodes is not None:
            rows = await self._read(lambda: self.adapter.episode_recent(user_id), context, 'episodes.recent')
            context.episodes = _select(rows, 'summary', limit=2)
        return context

    async def read(self, query, user_id, dialog, embedding):
        context, metrics = await self._read_current(query, user_id, dialog, embedding)
        legacy_mode = self.cfg.legacy_memory_read_mode
        if self.legacy_adapter is not None and legacy_mode != 'off' and self.cfg.memory_read_mode != 'legacy' and episodic_query(query):
            self.check()
            try:
                options = {'recent': recent_recall(query)}
                if getattr(self.legacy_adapter, 'supports_embeddings', False) is True:
                    options['embedding'] = embedding
                rows, report = await self.legacy_adapter.retrieve(query, user_id, **options)
            except Exception:
                rows, report = [], {'records': 0, 'degraded': ['legacy']}
            self.check()
            metrics['legacy'] = {'mode': legacy_mode, 'candidates': len(rows), 'records': report['records'],
                                 'degraded': report['degraded'], 'source': report.get('source', 'legacy_files')}
            if legacy_mode == 'unified' and self.cfg.memory_read_mode == 'unified':
                canonical = {' '.join(str(row.get('fact', row.get('summary', ''))).casefold().split()) for row in context.facts + context.episodes}
                context.legacy_evidence = [row for row in rows if ' '.join(row['text'].casefold().split()) not in canonical]
        return context, metrics

    async def _read_current(self, query, user_id, dialog, embedding):
        mode = self.cfg.memory_read_mode
        if mode == 'legacy':
            old = await self.legacy(query, user_id, dialog, embedding)
            return old, {'mode': mode, **old.diagnostics()}
        candidate = await self.retrieve(query, user_id, dialog, embedding)
        if mode == 'unified':
            return candidate, {'mode': mode, **candidate.diagnostics()}
        old = await self.legacy(query, user_id, dialog, embedding)
        # No query, dialogue text, fact text or episode summaries enter metrics.
        def keys(rows, text):
            return {str(row.get('id', row.get(text, ''))) for row in rows}
        return old, {'mode': mode, 'selected': old.diagnostics(), 'candidate': candidate.diagnostics(),
                     'facts_overlap': len(keys(old.facts, 'fact') & keys(candidate.facts, 'fact')),
                     'additional_episodes': len(keys(candidate.episodes, 'summary') - keys(old.episodes, 'summary'))}
