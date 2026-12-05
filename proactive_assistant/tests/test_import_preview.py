import hashlib
import json
import zipfile

import pytest

from assistant.memory.legacy import LegacyMemoryAdapter, export_legacy_snapshot
from assistant.memory.import_preview import preview_import


def legacy(tmp_path, rows, namespace='profile', user_id=1):
    root = tmp_path / namespace
    memory = root / 'memory'
    memory.mkdir(parents=True)
    (memory / 'wiki.json').write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
    path = tmp_path / (namespace + '.zip')
    export_legacy_snapshot(LegacyMemoryAdapter(memory, root / 'rag', owner_id=user_id, namespace=namespace), user_id, path)
    return path


def current(tmp_path, rows, user_id=1, layer='facts'):
    table = {'facts': 'memory_facts', 'episodes': 'episodes', 'documents': 'documents'}[layer]
    entries = [{'source_ref': f"postgres:{table}:{r['id']}", 'layer': layer, 'privacy': 'private', 'payload': r} for r in rows]
    encoded = ''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in entries).encode()
    manifest = {'version': 1, 'privacy': 'private', 'user_id': user_id, 'records': len(entries),
                'records_sha256': hashlib.sha256(encoded).hexdigest(), 'files': [], 'embedding_model': None}
    path = tmp_path / 'current.zip'
    with zipfile.ZipFile(path, 'x') as archive:
        archive.writestr('records.jsonl', encoded)
        archive.writestr('manifest.json', json.dumps(manifest))
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_exact_matches_duplicates_and_superseded_targets_are_not_merged(tmp_path):
    source = legacy(tmp_path, [{'id': 'a', 'text': 'Пишет Lyci'}, {'id': 'b', 'text': 'пишет  Lyci'},
                               {'id': 'c', 'text': 'не пишет Lyci'}, {'id': 'd', 'text': 'Ёж'}])
    target = current(tmp_path, [{'id': 1, 'user_id': 1, 'fact': 'Пишет Lyci'},
                                {'id': 2, 'user_id': 1, 'fact': 'не пишет Lyci', 'superseded_by': 1},
                                {'id': 3, 'user_id': 1, 'fact': 'еж'}])
    before = digest(source), digest(target)
    report = preview_import([source], current_snapshot=target)
    assert report['automatic_import'] is False
    assert report['summary']['legacy_records'] == 4
    assert report['summary']['dispositions'] == {'exact_target_match': 2, 'review_required': 2}
    assert report['summary']['current_records_excluded_from_comparison'] == 1
    assert len(report['duplicates']) == 1 and len(report['target_matches']) == 1
    assert report['summary']['requires_reembedding'] == 2
    assert len(report['records']) == 4
    assert before == (digest(source), digest(target))
    assert report == preview_import([source], current_snapshot=target)
    assert all('text_preview' not in row for row in report['records'])


def test_possible_name_changes_include_current_but_do_not_resolve_truth(tmp_path):
    source = legacy(tmp_path, [{'id': 'a', 'text': 'Меня зовут Саша.'}, {'id': 'b', 'text': 'меня зовут Саша!'}])
    target = current(tmp_path, [{'id': 1, 'user_id': 1, 'fact': 'Пользователя зовут Иван'}])
    report = preview_import([source], current_snapshot=target)
    assert len(report['possible_conflicts']) == 1
    conflict = report['possible_conflicts'][0]
    assert 'postgres:memory_facts:1' in conflict['source_refs']
    assert 'not_proven' in conflict['policy']
    assert all(row['verification'] == 'legacy_unverified' and row['disposition'] == 'review_required' for row in report['records'])


def test_explicit_values_conflict_but_unstructured_facts_stay_unverified(tmp_path):
    source = legacy(tmp_path, [
        {'id': 'a', 'text': 'Место Москва', 'subject': 'user', 'predicate': 'city', 'value': 'Москва'},
        {'id': 'b', 'text': 'Место Казань', 'subject': 'user', 'predicate': 'city', 'value': 'Казань'},
        {'id': 'c', 'text': 'Предпочитает отдых'}])
    report = preview_import([source])
    assert report['summary']['possible_conflict_groups'] == 1
    assert report['summary']['unstructured_facts_requiring_semantic_review'] == 1
    assert report['current_snapshot'] is None


def test_sensitive_and_empty_records_are_blocked_and_text_opt_in_is_redacted(tmp_path):
    secret = 'password = never-publish-this-value'
    source = legacy(tmp_path, [{'id': 'a', 'text': secret}, {'id': 'b', 'text': ''},
                              {'id': 'c', 'text': 'Нормальный факт', 'metadata': {'token': 'hidden-value'}},
                              {'id': 'd', 'text': 'Факт с вектором', 'embedding': [1, 0]}])
    report = preview_import([source], include_text=True)
    assert [r['disposition'] for r in report['records']] == ['blocked_sensitive', 'blocked_empty', 'blocked_sensitive', 'review_required']
    assert 'never-publish-this-value' not in json.dumps(report)
    assert report['summary']['legacy_vectors_with_unknown_model'] == 1
    assert report['summary']['requires_reembedding'] == 1
    assert all(r['embedding_model'] is None for r in report['records'])


def test_different_namespaces_can_be_compared_without_merging_sources(tmp_path):
    one = legacy(tmp_path, [{'id': 'a', 'text': 'Одинаковый факт'}], 'profile')
    two = legacy(tmp_path, [{'id': 'a', 'text': 'Одинаковый факт'}], 'source')
    report = preview_import([one, two])
    assert len(report['sources']) == 2 and len(report['records']) == 2
    assert len(report['duplicates']) == 1


def test_wrong_owner_repeated_archive_and_overlapping_namespaces_are_rejected(tmp_path):
    one = legacy(tmp_path, [{'id': 'a', 'text': 'Факт'}])
    with pytest.raises(ValueError):
        preview_import([one], user_id=2)
    with pytest.raises(ValueError):
        preview_import([one, one])
    other = tmp_path / 'another' / 'renamed.zip'
    other.parent.mkdir()
    other.write_bytes(one.read_bytes())
    with pytest.raises(ValueError):
        preview_import([one, other])
    overlapping = legacy(tmp_path / 'overlap', [{'id': 'a', 'text': 'Другая запись'}])
    with pytest.raises(ValueError):
        preview_import([one, overlapping])
    wrong_target = current(tmp_path, [{'id': 1, 'user_id': 2, 'fact': 'Чужое'}], user_id=2)
    with pytest.raises(ValueError):
        preview_import([one], current_snapshot=wrong_target)


def test_integrity_failure_and_declared_foreign_payload_are_rejected(tmp_path):
    source = legacy(tmp_path, [{'id': 'a', 'text': 'Факт'}])
    with zipfile.ZipFile(source) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        rows = [json.loads(line) for line in archive.read('records.jsonl').decode().splitlines()]
    rows[0]['payload']['user_id'] = 2
    encoded = (json.dumps(rows[0])+'\n').encode()
    manifest['sha256'] = hashlib.sha256(encoded).hexdigest()
    malformed = tmp_path / 'foreign.zip'
    with zipfile.ZipFile(malformed, 'x') as archive:
        archive.writestr('records.jsonl', encoded)
        archive.writestr('manifest.json', json.dumps(manifest))
    with pytest.raises(ValueError):
        preview_import([malformed])
    manifest['sha256'] = '0' * 64
    corrupt = tmp_path / 'corrupt.zip'
    with zipfile.ZipFile(corrupt, 'x') as archive:
        archive.writestr('records.jsonl', encoded)
        archive.writestr('manifest.json', json.dumps(manifest))
    with pytest.raises(ValueError):
        preview_import([corrupt])


@pytest.mark.parametrize('owner', [0, -1, True])
def test_invalid_owner_and_missing_snapshots(tmp_path, owner):
    with pytest.raises(ValueError):
        preview_import([], user_id=owner)
    with pytest.raises(ValueError):
        preview_import([])


def test_many_duplicate_records_are_grouped_without_pairwise_output(tmp_path):
    source = legacy(tmp_path, [{'id': str(n), 'text': 'Один текст'} for n in range(500)])
    report = preview_import([source])
    assert len(report['duplicates']) == 1 and len(report['duplicates'][0]['source_refs']) == 500
    assert len(json.dumps(report)) < 350_000


def test_layers_remain_separate_even_with_identical_text(tmp_path):
    memory = tmp_path / 'memory'
    memory.mkdir()
    text = 'user: вопрос\nassistant: ответ'
    (memory / 'wiki.json').write_text(json.dumps([{'id': 'fact', 'text': text}]), encoding='utf-8')
    (memory / 'timeline.jsonl').write_text(json.dumps({'user': 'вопрос', 'assistant': 'ответ'})+'\n', encoding='utf-8')
    source = tmp_path / 'legacy.zip'
    export_legacy_snapshot(LegacyMemoryAdapter(memory, tmp_path / 'rag'), 1, source)
    target = current(tmp_path, [{'id': 1, 'user_id': 1, 'summary': text}], layer='episodes')
    report = preview_import([source], current_snapshot=target)
    assert report['duplicates'] == []
    assert [row['disposition'] for row in report['records']] == ['review_required', 'exact_target_match']
    assert report['records'][0]['snapshot_sha256'] == report['sources'][0]['sha256']


def test_missing_document_vector_is_preserved_as_reembedding_requirement(tmp_path):
    memory = tmp_path / 'memory'
    memory.mkdir()
    rag = tmp_path / 'rag'
    db_path = tmp_path / 'chroma' / 'chroma.sqlite3'
    db_path.parent.mkdir()
    import sqlite3
    with sqlite3.connect(db_path) as db:
        db.executescript("""CREATE TABLE collections(id TEXT, name TEXT);
            CREATE TABLE segments(id TEXT, collection TEXT);
            CREATE TABLE embeddings(id INTEGER, embedding_id TEXT, created_at TEXT, segment_id TEXT);
            CREATE TABLE embedding_metadata(id INTEGER, key TEXT, string_value TEXT, int_value INTEGER, float_value REAL, bool_value INTEGER);
            INSERT INTO collections VALUES('c','documents'); INSERT INTO segments VALUES('s','c');
            INSERT INTO embeddings VALUES(1,'doc','2026','s');
            INSERT INTO embedding_metadata(id,key,string_value) VALUES(1,'chroma:document','Документ без вектора');""")
    source = tmp_path / 'documents.zip'
    export_legacy_snapshot(LegacyMemoryAdapter(memory, rag, db_path), 1, source)
    report = preview_import([source])
    assert report['records'][0]['layer'] == 'documents'
    assert report['records'][0]['requires_reembedding']
    assert report['records'][0]['embedding_model'] is None
