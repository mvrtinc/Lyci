import asyncio
from copy import deepcopy
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

from assistant.memory.archive import make_plan, import_plan, verify_archive, archive_snapshot, backup_archive, reindex_archive, recover_archive, validate_vector
from assistant.memory.legacy import LegacyMemoryAdapter, export_legacy_snapshot


def snapshot(root, rows=None, namespace='profile'):
    memory = root / 'memory'
    memory.mkdir(parents=True)
    rows = rows if rows is not None else [{'id': 'a', 'text': 'Обсуждали проект Lyci'}, {'id': 'b', 'text': 'Сохраняет историю бесед'}]
    (memory / 'wiki.json').write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
    destination = root / 'snapshot.zip'
    export_legacy_snapshot(LegacyMemoryAdapter(memory, root / 'rag', namespace=namespace), 1, destination)
    return destination


def create(tmp_path):
    source = snapshot(tmp_path / 'input')
    plan = make_plan([source])
    target = tmp_path / 'archive.sqlite3'
    result = import_plan(target, plan, [source])
    return source, plan, target, result


def test_import_is_atomic_idempotent_private_and_restorable(tmp_path):
    source, plan, target, first = create(tmp_path)
    assert first['imported'] == 2 and not first['already_completed']
    repeated = import_plan(target, plan, [source])
    assert repeated['already_completed'] and repeated['run_id'] == first['run_id']
    checked = verify_archive(target)
    assert checked == {'records': 2, 'by_layer': {'facts': 2}, 'indexed': 0, 'imports': 1}
    assert archive_snapshot(target, 2) == []
    assert archive_snapshot(target, 1, namespaces=('source',)) == []
    assert all(r['verification'] == 'legacy_unverified' and r['embedding_model'] is None for r in archive_snapshot(target, 1))
    restored = tmp_path / 'restored.sqlite3'
    assert backup_archive(target, restored) == checked
    assert archive_snapshot(target, 1) == archive_snapshot(restored, 1)
    with pytest.raises(FileExistsError):
        backup_archive(target, restored)


def test_selection_rechecks_conflicts_secrets_owner_and_plan(tmp_path):
    source = snapshot(tmp_path / 'input', [{'id': 'a', 'text': 'Меня зовут Саша'}, {'id': 'b', 'text': 'Меня зовут Иван'},
                                         {'id': 'c', 'text': 'password = private-test-value'}, {'id': 'd', 'text': 'Нормальная запись'}])
    plan = make_plan([source])
    assert len(plan['selected']) == 1 and len(plan['excluded']) == 3
    with pytest.raises(ValueError):
        make_plan([source], selected=['legacy:profile:wiki:c'])
    with pytest.raises(ValueError):
        make_plan([source], user_id=2)
    edited = deepcopy(plan)
    edited['trust'] = 'verified'
    target = tmp_path / 'forbidden.sqlite3'
    with pytest.raises(ValueError):
        import_plan(target, edited, [source])
    assert not target.exists()


def test_changed_record_rolls_back_whole_package_and_preserves_old_ids(tmp_path):
    _, _, target, _ = create(tmp_path)
    before = archive_snapshot(target, 1)
    changed = snapshot(tmp_path / 'changed', [{'id': '0', 'text': 'Новая строка'}, {'id': 'a', 'text': 'Изменённый исходник'}])
    plan = make_plan([changed])
    with pytest.raises(ValueError):
        import_plan(target, plan, [changed])
    assert archive_snapshot(target, 1) == before
    assert verify_archive(target)['imports'] == 1


def test_other_sqlite_database_and_tampered_mapping_are_rejected(tmp_path):
    source, plan, target, _ = create(tmp_path)
    unrelated = tmp_path / 'other.sqlite3'
    with closing(sqlite3.connect(unrelated)) as db:
        db.execute('CREATE TABLE user_data(value TEXT)')
        db.commit()
    with pytest.raises(ValueError):
        import_plan(unrelated, plan, [source])
    with closing(sqlite3.connect(unrelated)) as db:
        assert db.execute('SELECT name FROM sqlite_master WHERE type="table"').fetchall() == [('user_data',)]
    with closing(sqlite3.connect(target)) as db:
        db.execute("UPDATE archive_import_items SET snapshot_sha256='wrong'")
        db.commit()
    with pytest.raises(ValueError):
        verify_archive(target)


@pytest.mark.asyncio
async def test_real_model_provenance_required_for_semantic_retrieval(tmp_path):
    _, _, target, _ = create(tmp_path)
    identity = {'name': 'test-local', 'dimensions': 3, 'fingerprint': 'test-fixture'}

    async def embed(texts):
        return [[1., 0., 0.] for _ in texts]

    result = await reindex_archive(target, SimpleNamespace(embed=embed), identity)
    assert result == {'indexed': 2, 'unchanged': 0}
    assert verify_archive(target)['indexed'] == 2
    assert (await reindex_archive(target, SimpleNamespace(embed=embed), identity))['indexed'] == 0
    adapter = LegacyMemoryAdapter(tmp_path / 'empty', tmp_path / 'rag', archive_path=target, embedding_identity=identity)
    found, report = await adapter.retrieve('несвязанный запрос', 1, embedding=[1., 0., 0.])
    assert found and report['source'] == 'sqlite_archive'
    adapter.embedding_identity = {**identity, 'fingerprint': 'different-model'}
    assert (await adapter.retrieve('несвязанный запрос', 1, embedding=[1., 0., 0.]))[0] == []
    assert (await adapter.retrieve('Lyci', 1))[0]
    await adapter.drain()


@pytest.mark.asyncio
async def test_failed_or_cancelled_encoder_never_marks_vector_valid(tmp_path):
    _, _, target, _ = create(tmp_path)
    identity = {'name': 'test', 'dimensions': 3, 'fingerprint': 'fixture'}

    async def bad(texts):
        return [[float('nan'), 0, 0] for _ in texts]

    with pytest.raises(ValueError):
        await reindex_archive(target, SimpleNamespace(embed=bad), identity)
    assert verify_archive(target)['indexed'] == 0

    async def cancelled(texts):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await reindex_archive(target, SimpleNamespace(embed=cancelled), identity)
    assert verify_archive(target)['indexed'] == 0


def test_archive_corruption_does_not_silently_load_old_stores(tmp_path):
    _, _, target, _ = create(tmp_path)
    with closing(sqlite3.connect(target)) as db:
        db.execute("UPDATE archive_records SET text='corrupted'")
        db.commit()
    with pytest.raises(ValueError):
        verify_archive(target)
    with pytest.raises(ValueError):
        LegacyMemoryAdapter(tmp_path / 'old', tmp_path / 'rag', archive_path=target).snapshot(1)


@pytest.mark.parametrize('vector', [[0., 0., 0.], [1e300, 1e300, 1e300], [True, 0, 0], [1, 0]])
def test_invalid_vectors_are_rejected(vector):
    with pytest.raises(ValueError):
        validate_vector(vector, 3)


def test_process_death_rolls_back_without_replaying_import(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    _, _, target, _ = create(tmp_path)
    before = archive_snapshot(target, 1)
    source = snapshot(tmp_path / 'new', [{'id': 'new', 'text': 'New archival record'}])
    plan = make_plan([source])
    plan_path = tmp_path / 'plan.json'
    plan_path.write_text(json.dumps(plan), encoding='utf-8')
    code = """
import json,os,sqlite3,sys
from pathlib import Path
from assistant.memory.archive import import_plan
original=sqlite3.connect
class Crash(sqlite3.Connection):
    def execute(self, sql, *args, **kwargs):
        result=super().execute(sql,*args,**kwargs)
        if sql.startswith('INSERT INTO archive_records'):
            os._exit(71)
        return result
sqlite3.connect=lambda *a,**kw: original(*a, factory=Crash, **kw)
import_plan(sys.argv[1],json.loads(Path(sys.argv[2]).read_text()),[Path(sys.argv[3])])
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
    result = subprocess.run([sys.executable, '-c', code, str(target), str(plan_path), str(source)],
                            env=env, capture_output=True, timeout=20)
    assert result.returncode == 71
    assert recover_archive(target)['records'] == len(before)
    assert archive_snapshot(target, 1) == before
    assert verify_archive(target)['imports'] == 1


def test_namespaces_require_explicit_selection_and_keep_original_refs(tmp_path):
    profile = snapshot(tmp_path / 'profile')
    source = snapshot(tmp_path / 'source', namespace='source')
    target = tmp_path / 'archive.sqlite3'
    import_plan(target, make_plan([profile, source]), [profile, source])
    assert len(archive_snapshot(target, 1)) == 2
    selected = LegacyMemoryAdapter(tmp_path / 'old', tmp_path / 'rag', archive_path=target,
                                  archive_namespaces=('profile', 'source'))
    records, report = selected.snapshot(1)
    assert len(records) == 4 and report['source'] == 'sqlite_archive'
    assert {row['source_ref'].split(':')[1] for row in records} == {'profile', 'source'}


def test_cli_plan_apply_verify_and_backup(tmp_path):
    from pathlib import Path
    import subprocess
    import sys
    source = snapshot(tmp_path / 'input')
    plan = tmp_path / 'plan.json'
    target, backup = tmp_path / 'archive.sqlite3', tmp_path / 'backup.sqlite3'
    script = Path(__file__).resolve().parents[2] / 'scripts/import_memory_archive.py'
    def run(*args):
        result = subprocess.run([sys.executable, '-X', 'utf8', str(script), *map(str, args)],
                                capture_output=True, timeout=20)
        assert result.returncode == 0, result.stderr.decode('utf-8', 'replace')
        return json.loads(result.stdout)
    assert run('plan', '--legacy', source, '--destination', plan)['selected'] == 2
    assert run('apply', '--legacy', source, '--plan', plan, '--database', target)['imported'] == 2
    assert run('apply', '--legacy', source, '--plan', plan, '--database', target)['already_completed']
    assert run('verify', '--database', target)['records'] == 2
    assert run('backup', '--database', target, '--destination', backup)['records'] == 2
    assert run('recover', '--database', backup)['imports'] == 1


@pytest.mark.parametrize('namespaces', [(), ('profile', 'profile'), ('../escape',), 'profile'])
def test_invalid_archive_namespace_configuration(namespaces):
    from assistant.config import AppConfig
    with pytest.raises(ValueError):
        AppConfig(memory_archive_namespaces=namespaces)
