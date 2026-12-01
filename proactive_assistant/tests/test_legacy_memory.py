import hashlib
import json
import sqlite3
import zipfile

import pytest

from assistant.memory.legacy import LegacyMemoryAdapter, export_legacy_snapshot, verify_legacy_snapshot, restore_legacy_snapshot
from assistant.memory.manager import MemoryManager, ProactiveMemoryAdapter
from conftest import make_cfg


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


@pytest.fixture
def adapter(tmp_path):
    memory, rag = tmp_path/'memory_system/data', tmp_path/'databases'
    write(memory/'wiki.json', [{'id': 'w1', 'text': 'Проект Lyci использует память', 'confidence': .9, 'source': 'dialogue'}])
    write(memory/'graph.json', {'nodes': [{'id': 'g1', 'text': 'Проект Lyci', 'embedding': [1, 0]}],
                              'edges': [{'source': 'g1', 'target': 'g2', 'relation': 'related_to'}]})
    (memory/'timeline.jsonl').write_text(json.dumps({'user': 'Обсудим Lyci', 'assistant': 'Обсудили память', 'timestamp': '2026-01-01'}, ensure_ascii=False)+'\n', encoding='utf-8')
    write(rag/'user_memory/facts.json', ['Пишет проект Lyci'])
    write(rag/'lucy_experience/experiences.json', [{'id': 'e1', 'text': 'Обсуждали Lyci', 'rating': 4}])
    return LegacyMemoryAdapter(memory, rag)


def hashes(root):
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


def test_snapshot_preserves_layers_provenance_and_source_bytes(adapter, tmp_path):
    before = hashes(tmp_path)
    first, report = adapter.snapshot(1)
    second, _ = adapter.snapshot(1)
    assert first == second and len(first) == 5 and not report['degraded']
    assert {row['layer'] for row in first} == {'facts', 'episodes'}
    assert all(row['verification'] == 'legacy_unverified' and row['embedding_model'] is None for row in first)
    node = next(row for row in first if row['kind'] == 'graph_entity')
    assert node['payload']['embedding'] == [1, 0] and node['payload']['related_edges']
    assert hashes(tmp_path) == before
    assert adapter.snapshot(2)[0] == []


@pytest.mark.asyncio
async def test_retrieval_is_lexical_and_private_and_corrupt_source_isolated(adapter):
    write(adapter.memory_dir/'wiki.json', [{'id': 'secret', 'text': 'Lyci password = unsafe-example-value'}])
    (adapter.memory_dir/'graph.json').write_text('{broken', encoding='utf-8')
    rows, report = await adapter.retrieve('Lyci', 1)
    assert rows and report['degraded'] == ['graph']
    assert not any(row['kind'] == 'wiki_fact' for row in rows)
    rows, _ = await adapter.retrieve('в прошлый раз', 1, recent=True)
    assert rows and all(row['layer'] == 'episodes' for row in rows)


def test_duplicate_ids_and_duplicate_text_are_preserved_in_export(adapter):
    write(adapter.memory_dir/'wiki.json', [{'id': 'same', 'text': 'Lyci'}, {'id': 'same', 'text': 'Lyci'}])
    rows, _ = adapter.snapshot(1)
    refs = [row['source_ref'] for row in rows]
    assert len(refs) == len(set(refs))
    assert len([r for r in rows if r['kind'] == 'wiki_fact']) == 2


def test_actual_chroma_sqlite_schema_readonly_and_owner_filter(tmp_path):
    db_path = tmp_path/'chroma.sqlite3'
    with sqlite3.connect(db_path) as db:
        db.executescript('''CREATE TABLE collections(id TEXT,name TEXT); CREATE TABLE segments(id TEXT,collection TEXT);
            CREATE TABLE embeddings(id INTEGER,segment_id TEXT,embedding_id TEXT,created_at TEXT);
            CREATE TABLE embedding_metadata(id INTEGER,key TEXT,string_value TEXT,int_value INTEGER,float_value REAL,bool_value INTEGER);
            INSERT INTO collections VALUES('c','user_memory'); INSERT INTO segments VALUES('s','c');
            INSERT INTO embeddings VALUES(1,'s','record-1','2026-01-01'),(2,'s','record-2','2026-01-01');
            INSERT INTO embedding_metadata(id,key,string_value) VALUES(1,'chroma:document','Проект Lyci'),(2,'chroma:document','Other user');
            INSERT INTO embedding_metadata(id,key,int_value) VALUES(2,'user_id',2);''')
    before = db_path.read_bytes()
    adapter = LegacyMemoryAdapter(tmp_path/'missing', tmp_path/'no-rag', db_path)
    rows, report = adapter.snapshot(1)
    assert not report['degraded'] and len(rows) == 1
    assert rows[0]['payload']['id'] == 'record-1' and rows[0]['embedding_model'] is None
    assert db_path.read_bytes() == before


def test_export_restore_keeps_full_records_and_does_not_overwrite(adapter, tmp_path):
    destination = tmp_path/'export.zip'
    manifest = export_legacy_snapshot(adapter, 1, destination)
    checked, rows = verify_legacy_snapshot(destination)
    assert manifest == checked and len(rows) == 5
    restored = tmp_path/'restored'
    restore_legacy_snapshot(destination, restored)
    actual = [json.loads(line) for line in (restored/'records.jsonl').read_text(encoding='utf-8').splitlines()]
    assert actual == rows
    with pytest.raises(FileExistsError):
        export_legacy_snapshot(adapter, 1, destination)
    with pytest.raises(FileExistsError):
        restore_legacy_snapshot(destination, restored)
    with pytest.raises(ValueError):
        export_legacy_snapshot(adapter, 1, adapter.memory_dir/'bad.zip')


@pytest.mark.asyncio
async def test_shadow_returns_original_context_unified_labels_archive_and_off_does_not_read(adapter):
    stores = ProactiveMemoryAdapter(None, None)
    shadow, metrics = await MemoryManager(make_cfg(), stores, legacy_adapter=adapter).read('Lyci', 1, 'dialogue', None)
    assert shadow.legacy_evidence == [] and metrics['legacy']['candidates'] > 0
    unified, _ = await MemoryManager(make_cfg(legacy_memory_read_mode='unified'), stores, legacy_adapter=adapter).read('Lyci', 1, 'dialogue', None)
    assert unified.legacy_evidence and not unified.facts
    off, metrics = await MemoryManager(make_cfg(legacy_memory_read_mode='off'), stores, legacy_adapter=adapter).read('Lyci', 1, 'dialogue', None)
    assert off.legacy_evidence == [] and 'legacy' not in metrics
    greeting, metrics = await MemoryManager(make_cfg(), stores, legacy_adapter=adapter).read('Привет!', 1, 'dialogue', None)
    assert greeting.legacy_evidence == [] and 'legacy' not in metrics


@pytest.mark.asyncio
async def test_cancellation_after_legacy_read_is_not_swallowed(adapter):
    checks = 0
    class Cancelled(Exception):
        pass
    def guard():
        nonlocal checks
        checks += 1
        if checks == 2:
            raise Cancelled()
    with pytest.raises(Cancelled):
        await MemoryManager(make_cfg(), ProactiveMemoryAdapter(None, None), legacy_adapter=adapter, guard=guard).read('Lyci', 1, '', None)


def test_corrupt_store_prevents_silent_partial_export(adapter, tmp_path):
    (adapter.memory_dir/'timeline.jsonl').write_text('{broken', encoding='utf-8')
    rows, report = adapter.snapshot(1)
    assert rows and report['degraded'] == ['timeline']
    path = tmp_path/'partial.zip'
    with pytest.raises(ValueError):
        export_legacy_snapshot(adapter, 1, path)
    assert not path.exists()


def test_corrupt_archive_is_rejected_before_restore_directory_is_created(adapter, tmp_path):
    valid, broken = tmp_path/'valid.zip', tmp_path/'broken.zip'
    export_legacy_snapshot(adapter, 1, valid)
    with zipfile.ZipFile(valid) as source, zipfile.ZipFile(broken, 'w') as destination:
        destination.writestr('manifest.json', source.read('manifest.json'))
        destination.writestr('records.jsonl', source.read('records.jsonl') + b'{}\n')
    with pytest.raises(ValueError):
        restore_legacy_snapshot(broken, tmp_path/'restore')
    assert not (tmp_path/'restore').exists()


def test_export_for_another_owner_is_rejected(adapter, tmp_path):
    with pytest.raises(PermissionError):
        export_legacy_snapshot(adapter, 2, tmp_path/'other.zip')
    assert not (tmp_path/'other.zip').exists()


@pytest.mark.asyncio
async def test_shutdown_rejects_late_archive_reads(adapter):
    await adapter.drain()
    with pytest.raises(RuntimeError, match='завершает работу'):
        await adapter.retrieve('Lyci', 1)
