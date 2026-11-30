"""Real vectors and relational memory; only a private temporary schema is used."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio

from assistant.memory.facts import FactStore, ExtractedFact
from assistant.memory.episodes import EpisodeStore
from assistant.memory.manager import MemoryManager, ProactiveMemoryAdapter
from assistant.memory.snapshot import export_snapshot, verify_snapshot, restore_snapshot_files
from conftest import make_cfg


@pytest_asyncio.fixture
async def memory_pool():
    dsn = os.getenv('LYCI_TEST_DATABASE_URL')
    if not dsn:
        pytest.skip('Нужен LYCI_TEST_DATABASE_URL')
    schema = 'lyci_memory_test_' + uuid4().hex
    admin = await asyncpg.connect(dsn)
    pool = None
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3, server_settings={'search_path':schema + ',public'})
        sql = (Path(__file__).resolve().parents[1] / 'db/schema.sql').read_text(encoding='utf-8')
        sql = '\n'.join(line for line in sql.splitlines() if not line.startswith('\\') and not line.startswith('CREATE EXTENSION')).replace(':vec_dim', '3')
        await pool.execute(sql)
        await pool.execute("INSERT INTO users(id) VALUES(1),(2)")
        await pool.execute("""INSERT INTO memory_facts(user_id,fact,fact_norm,confidence,embedding) VALUES
            (1,'Пишет проект Lyci','lyci',.9,'[1,0,0]'),
            (2,'Чужой секрет','other',.9,'[1,0,0]'),
            (1,'Постороннее','noise',.9,'[0,1,0]'),
            (1,'Ненадёжное','weak',.1,'[1,0,0]'),
            (1,'Без вектора','no-vector',.8,NULL)""")
        await pool.execute("""INSERT INTO episodes(user_id,summary,embedding) VALUES
            (1,'Обсуждали память Lyci','[1,0,0]'),
            (2,'Чужой разговор','[1,0,0]'),
            (1,'Не по теме','[0,1,0]')""")
        yield pool
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


@pytest.mark.asyncio
async def test_retrieval_respects_user_vectors_and_confidence(memory_pool):
    cfg = make_cfg()
    adapter = ProactiveMemoryAdapter(FactStore(cfg, None, memory_pool), EpisodeStore(cfg, None, memory_pool))
    context, _ = await MemoryManager(cfg, adapter).read('Lyci', 1, 'active dialogue', [1,0,0])
    assert [row['fact'] for row in context.facts] == ['Пишет проект Lyci']
    assert [row['summary'] for row in context.episodes] == ['Обсуждали память Lyci']
    assert all(row['source_ref'].startswith('postgres:') for row in context.facts + context.episodes)


@pytest.mark.asyncio
async def test_relational_fallback_does_not_require_an_embedding(memory_pool):
    cfg = make_cfg()
    await memory_pool.execute("UPDATE memory_facts SET superseded_by=(SELECT id FROM memory_facts WHERE fact_norm='no-vector') WHERE fact_norm='lyci'")
    adapter = ProactiveMemoryAdapter(FactStore(cfg, None, memory_pool), EpisodeStore(cfg, None, memory_pool))
    context, _ = await MemoryManager(cfg, adapter).read('fact', 1, 'dialogue', None)
    texts = [row['fact'] for row in context.facts]
    assert 'Без вектора' in texts
    assert not any(value in texts for value in ('Пишет проект Lyci', 'Ненадёжное', 'Чужой секрет'))


@pytest.mark.asyncio
async def test_snapshot_restores_records_and_raw_dialogues_without_changing_sources(memory_pool, tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    original = 'user: сохраняем русские слова\nassistant: ответ\n'.encode('utf-8')
    (source / 'dialogue.jsonl').write_bytes(original)
    destination = tmp_path / 'memory.zip'
    manifest = await export_snapshot(memory_pool, 1, {'dialogues': source}, destination)
    checked, records = verify_snapshot(destination)
    assert manifest == checked
    assert records and all(row['payload']['user_id'] == 1 for row in records)
    assert any(row['payload'].get('embedding') for row in records)
    restore_snapshot_files(destination, tmp_path / 'restored')
    assert (tmp_path / 'restored/files/0/dialogue.jsonl').read_bytes() == original
    assert (source / 'dialogue.jsonl').read_bytes() == original
    restored_records = [json.loads(line) for line in (tmp_path / 'restored/records.jsonl').read_text(encoding='utf-8').splitlines()]
    assert restored_records == records
    assert await memory_pool.fetchval('SELECT COUNT(*) FROM memory_facts') == 5
    with pytest.raises(FileExistsError):
        restore_snapshot_files(destination, source)


@pytest.mark.asyncio
async def test_episodes_store_full_exchange_as_a_searchable_vector(memory_pool):
    seen = []

    async def summarize(system, text, **kwargs):
        seen.append(text)
        return {'summary':'Разговор о памяти Lyci', 'importance':.9}

    async def vector(text):
        return [1.,0.,0.]

    store = EpisodeStore(make_cfg(), SimpleNamespace(chat_json=summarize, embed_one=vector), memory_pool)
    identifier = await store.summarize_and_store('user: вопрос\nassistant: ответ', 1)
    assert 'assistant: ответ' in seen[0]
    rows = await store.search([1,0,0], 1)
    assert any(row['id'] == identifier for row in rows)


@pytest.mark.asyncio
async def test_relational_fact_and_episode_survive_encoder_failure(memory_pool):
    async def unavailable(text):
        raise OSError('offline encoder')

    async def summarize(*args, **kwargs):
        return {'summary': 'Сохранили эпизод без вектора', 'importance': .9}

    cfg = make_cfg()
    llm = SimpleNamespace(embed_one=unavailable, chat_json=summarize)
    facts = FactStore(cfg, llm, memory_pool)
    assert await facts.store([ExtractedFact('Новый важный факт', confidence=.9)], 1) == 1
    fact = await memory_pool.fetchrow("SELECT embedding,confidence FROM memory_facts WHERE fact='Новый важный факт'")
    assert fact['embedding'] is None and fact['confidence'] == pytest.approx(.9)
    identifier = await EpisodeStore(cfg, llm, memory_pool).summarize_and_store('user: вопрос\nassistant: ответ', 1)
    assert identifier is not None
    assert await memory_pool.fetchval('SELECT embedding FROM episodes WHERE id=$1', identifier) is None


@pytest.mark.asyncio
async def test_greeting_does_not_pull_even_semantically_similar_episodes(memory_pool):
    cfg = make_cfg()
    adapter = ProactiveMemoryAdapter(FactStore(cfg, None, memory_pool), EpisodeStore(cfg, None, memory_pool))
    context, _ = await MemoryManager(cfg, adapter).read('Привет!', 1, 'active dialogue', [1,0,0])
    assert not context.episodes
