"""One owner of post-turn facts/episodes; never replay an uncertain write."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging

log = logging.getLogger(__name__)


class MemoryWriteGateway:
    def __init__(self, facts, episodes):
        self.facts, self.episodes = facts, episodes
        self._seen = OrderedDict()

    def submit(self, user_id, user_text, reply, *, turn_id=None, should_continue=None, observer=None):
        if not user_text.strip() or not reply.strip():
            return None
        key = (user_id, turn_id) if turn_id else None
        if key is not None and key in self._seen:
            return None
        if should_continue is not None and not should_continue():
            return None
        # Remember acceptance, including failed/partial writes: never retry them
        # implicitly. This bounded process cache is not durable deduplication.
        if key is not None:
            self._seen[key] = True
            while len(self._seen) > 2048:
                self._seen.popitem(last=False)
        task = asyncio.create_task(self.persist(user_id, user_text, reply, should_continue=should_continue))
        if observer is not None:
            observer(task)
        return task

    async def persist(self, user_id, user_text, reply, *, should_continue=None):
        def wanted():
            return should_continue is None or should_continue()
        report = {'facts': 'skipped', 'episodes': 'skipped'}
        if not user_text.strip() or not reply.strip() or not wanted():
            return report
        try:
            facts = await self.facts.extract_from_dialog(user_text)
            if not wanted():
                return report
            if facts:
                await self.facts.store(facts, user_id, should_continue=wanted)
            report['facts'] = 'processed'
        except Exception:
            report['facts'] = 'failed'
            log.exception('Сохранение фактов через общий маршрут не удалось')
        try:
            if wanted():
                await self.episodes.summarize_and_store('user: ' + user_text + '\nassistant: ' + reply,
                    user_id, should_continue=wanted)
                report['episodes'] = 'processed'
        except Exception:
            report['episodes'] = 'failed'
            log.exception('Сохранение эпизода через общий маршрут не удалось')
        return report
