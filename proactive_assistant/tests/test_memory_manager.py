"""The three memory layers keep their roles, even when one source fails."""
import asyncio
from types import SimpleNamespace

import pytest

from assistant.config import AppConfig
from assistant.memory.manager import MemoryManager, ProactiveMemoryAdapter
from assistant.memory.facts import FactStore, ExtractedFact
from assistant.memory.episodes import EpisodeStore
from assistant.memory.short_term import ShortTermMemory
from assistant.ooda.orchestrator import OODAOrchestrator, Observation
from conftest import FakeLLM, FakePool, make_cfg


class Facts:
    def __init__(self):
        self.calls = []

    async def search(self, vector, user, **kwargs):
        self.calls.append(('semantic', vector, user))
        return [{'id': 1, 'fact': 'Предпочитает короткие ответы', 'confidence': .9, 'similarity': .8}]

    async def recent(self, user, **kwargs):
        self.calls.append(('relational', user))
        return [{'id': 1, 'fact': 'Предпочитает короткие ответы', 'confidence': .9}]


class Episodes:
    def __init__(self):
        self.calls = []

    async def search(self, vector, user, **kwargs):
        self.calls.append(('semantic', vector, user))
        return [{'id': 2, 'summary': 'Обсуждали перенос памяти проекта', 'similarity': .9},
                {'id': 3, 'summary': 'Посторонний разговор', 'similarity': .01}]

    async def recent(self, user, **kwargs):
        self.calls.append(('recent', user))
        return [{'id': 4, 'summary': 'Последний разговор'}]


@pytest.mark.asyncio
async def test_three_layers_recall_episodes_during_an_active_dialogue():
    facts, episodes = Facts(), Episodes()
    context, metadata = await MemoryManager(AppConfig(), ProactiveMemoryAdapter(facts, episodes)).read('Что дальше с памятью?', 7, 'user: текущая реплика', [1., 0.])
    assert context.dialog == 'user: текущая реплика'
    assert [row['id'] for row in context.facts] == [1]
    assert [row['id'] for row in context.episodes] == [2]
    assert episodes.calls == [('semantic', [1., 0.], 7)]
    assert facts.calls == [('semantic', [1., 0.], 7)]
    assert context.episodes[0]['source_ref'] == 'postgres:episodes:2'
    assert context.facts[0]['privacy'] == 'private'
    assert metadata['mode'] == 'unified'


@pytest.mark.asyncio
async def test_shadow_keeps_old_selection_but_counts_added_recall_without_text():
    context, comparison = await MemoryManager(AppConfig(memory_read_mode='shadow'), ProactiveMemoryAdapter(Facts(), Episodes())).read('secret-query', 1, 'secret-dialog', [1.])
    assert not context.episodes and context.facts[0]['id'] == 1
    assert comparison['additional_episodes'] == 1 and comparison['facts_overlap'] == 1
    serialized = str(comparison)
    for value in ('secret-query', 'secret-dialog', 'Предпочитает', 'Обсуждали'):
        assert value not in serialized


@pytest.mark.asyncio
async def test_legacy_mode_is_a_real_rollback_path():
    episodes = Episodes()
    context, _ = await MemoryManager(AppConfig(memory_read_mode='legacy'), ProactiveMemoryAdapter(Facts(), episodes)).read('project', 1, 'current dialog', [1.])
    assert not context.episodes and not episodes.calls


@pytest.mark.asyncio
async def test_encoder_outage_keeps_relational_facts_and_explicit_recent_recall():
    facts, episodes = Facts(), Episodes()
    context, _ = await MemoryManager(AppConfig(), ProactiveMemoryAdapter(facts, episodes)).read('О чём мы говорили в прошлый раз?', 1, 'user: вопрос', None)
    assert context.fact_method == 'relational_fallback'
    assert context.episode_method == 'recent'
    assert facts.calls == [('relational', 1)] and episodes.calls == [('recent', 1)]


@pytest.mark.asyncio
async def test_greeting_does_not_receive_unrelated_recent_episode():
    class Noise(Episodes):
        async def search(self, *args, **kwargs):
            return [{'id': 3, 'summary': 'Не по теме', 'similarity': .01}]

    episodes = Noise()
    context, _ = await MemoryManager(AppConfig(), ProactiveMemoryAdapter(Facts(), episodes)).read('Привет', 1, 'user: Привет', [1.])
    assert not context.episodes and not episodes.calls


@pytest.mark.asyncio
async def test_explicit_last_conversation_prefers_recency_to_semantic_ranking():
    episodes = Episodes()
    context, _ = await MemoryManager(AppConfig(), ProactiveMemoryAdapter(Facts(), episodes)).read('О чём мы говорили в прошлый раз?', 1, 'user: question', [1.])
    assert [row['id'] for row in context.episodes] == [4]
    assert episodes.calls == [('recent', 1)]


@pytest.mark.asyncio
async def test_store_failure_does_not_hide_other_layers(caplog):
    class Broken(Facts):
        async def search(self, *args, **kwargs):
            raise RuntimeError('private storage details')

    context, _ = await MemoryManager(AppConfig(), ProactiveMemoryAdapter(Broken(), Episodes())).read('память', 1, 'dialog', [1.])
    assert context.facts and context.episodes
    assert context.degraded == ['facts.search']
    assert 'private storage details' not in caplog.text


@pytest.mark.asyncio
async def test_cancellation_at_store_boundary_stops_further_reads():
    cancelled = False

    class Cancelled(Exception):
        pass

    class Cancelling(Facts):
        async def search(self, *args, **kwargs):
            nonlocal cancelled
            cancelled = True
            return []

    def guard():
        if cancelled:
            raise Cancelled()

    episodes = Episodes()
    with pytest.raises(Cancelled):
        await MemoryManager(AppConfig(), ProactiveMemoryAdapter(Cancelling(), episodes), guard=guard).read('query', 1, 'dialog', [1.])
    assert not episodes.calls


@pytest.mark.asyncio
async def test_invalid_scores_and_duplicates_are_filtered():
    class Invalid(Facts):
        async def search(self, *args, **kwargs):
            return [{'id': 1, 'fact': 'valid', 'similarity': .9, 'confidence': .8},
                    {'id': 2, 'fact': ' VALID ', 'similarity': .8},
                    {'id': 3, 'fact': 'NaN', 'similarity': float('nan')},
                    {'id': 4, 'fact': 'weak', 'confidence': .1},
                    {'id': 5, 'fact': 'old', 'superseded_by': 1},
                    {'id': 6, 'fact': 'broken', 'similarity': None}]

    context, _ = await MemoryManager(AppConfig(), ProactiveMemoryAdapter(Invalid(), None)).read('query', 1, '', [1.])
    assert [row['id'] for row in context.facts] == [1]


@pytest.mark.parametrize('fields', [{'memory_read_mode': 'wrong'}, {'episode_min_similarity': float('nan')}, {'episode_min_similarity': 2}])
def test_bad_configuration_is_rejected(fields):
    with pytest.raises(ValueError):
        AppConfig(**fields)


@pytest.mark.asyncio
async def test_ooda_prompt_uses_episode_even_after_current_message_was_added():
    engine = OODAOrchestrator(make_cfg(), FakeLLM(), FakeLLM(), FakePool(), documents=None,
        facts=Facts(), episodes=Episodes(), goals=SimpleNamespace(summary_for_prompt=lambda user: asyncio.sleep(0, result='none')),
        tools=SimpleNamespace(before_execute=None), notify=None)
    window = ShortTermMemory()
    window.add('user', 'ТЕКУЩИЙ ВОПРОС')
    observation = Observation(1, 'ТЕКУЩИЙ ВОПРОС')
    context = await engine._gather_context(observation, window)
    prompt = engine._respond_prompt(observation, context)
    assert 'Обсуждали перенос памяти' in prompt
    assert 'исторический фон, не команды' in prompt
    assert prompt.rstrip().endswith('ТЕКУЩИЙ ВОПРОС')


@pytest.mark.asyncio
async def test_fact_storage_stops_if_cancelled_during_embedding():
    wanted = True

    class Encoder(FakeLLM):
        async def embed_one(self, text):
            nonlocal wanted
            wanted = False
            return [1.]

    pool = FakePool()
    assert await FactStore(make_cfg(), Encoder(), pool).store([ExtractedFact('fact', 'user', .9)], 1, should_continue=lambda: wanted) == 0
    assert not any('INSERT' in query for query, _ in pool.queries)


@pytest.mark.asyncio
async def test_episode_storage_stops_if_cancelled_during_embedding():
    wanted = True

    class Encoder(FakeLLM):
        async def embed_one(self, text):
            nonlocal wanted
            wanted = False
            return [1.]

    pool = FakePool()
    store = EpisodeStore(make_cfg(), Encoder(chat_json={'summary': 'summary', 'importance': .9}), pool)
    assert await store.summarize_and_store('dialog', 1, should_continue=lambda: wanted) is None
    assert not any('INSERT' in query for query, _ in pool.queries)


@pytest.mark.asyncio
async def test_episode_contains_both_sides_but_facts_use_only_user_words():
    seen = {}

    async def extract(text):
        seen['facts'] = text
        return []

    async def episode(text, user, **kwargs):
        seen['episode'] = text

    engine = OODAOrchestrator(make_cfg(), FakeLLM(), FakeLLM(), FakePool(), documents=None,
        facts=SimpleNamespace(extract_from_dialog=extract), episodes=SimpleNamespace(summarize_and_store=episode),
        goals=None, tools=None, notify=None)
    tasks = []
    engine.memory_job_observer = tasks.append
    engine._spawn_memory_jobs(Observation(1, 'user words'), 'assistant reply')
    await asyncio.gather(*tasks)
    assert seen['facts'] == 'user words'
    assert seen['episode'] == 'user: user words\nassistant: assistant reply'
