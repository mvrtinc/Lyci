"""Verified private archive import; canonical facts/episodes are never modified."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from .import_preview import _checked, preview_import
from .legacy import verify_legacy_snapshot


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def make_plan(snapshots, *, user_id=1, current_snapshot=None, selected=None):
    report = preview_import(snapshots, user_id=user_id, current_snapshot=current_snapshot)
    eligible = {row['source_ref'] for row in report['records']
                if not row['disposition'].startswith('blocked_') and not row.get('possible_conflicts')}
    selection = sorted(eligible if selected is None else selected)
    if len(selection) != len(set(selection)) or not set(selection) <= eligible:
        raise ValueError('Выбор содержит повторные, спорные или заблокированные записи')
    return {'format': 'lyci-memory-import-plan', 'version': 1, 'privacy': 'private', 'user_id': user_id,
            'sources': report['sources'], 'current_snapshot': report['current_snapshot'], 'selected': selection,
            'excluded': [{'source_ref': row['source_ref'], 'reasons': row['reasons'] +
                          (['not_selected'] if row['source_ref'] in eligible else [])}
                         for row in report['records'] if row['source_ref'] not in selection],
            'trust': 'legacy_unverified', 'destination': 'archive_only'}


def _open_read(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    if db.execute('PRAGMA user_version').fetchone()[0] != 1:
        db.close()
        raise ValueError('Неизвестный формат архива памяти')
    return db


def _schema(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    if version != 1:
        if version != 0 or db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]:
            raise ValueError('Назначение не является архивом Lyci')
        db.execute("""CREATE TABLE archive_records(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, source_ref TEXT NOT NULL,
            namespace TEXT NOT NULL, layer TEXT NOT NULL CHECK(layer IN ('facts','episodes','documents')),
            text TEXT NOT NULL, record_json TEXT NOT NULL, record_sha256 TEXT NOT NULL,
            verification TEXT NOT NULL CHECK(verification='legacy_unverified'),
            embedding_json TEXT, embedding_model_json TEXT, embedding_text_sha256 TEXT,
            UNIQUE(user_id,source_ref))""")
        db.execute("""CREATE TABLE archive_imports(
            run_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, plan_json TEXT NOT NULL,
            imported INTEGER NOT NULL, reused INTEGER NOT NULL,
            completed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))""")
        db.execute("""CREATE TABLE archive_import_items(
            run_id TEXT NOT NULL REFERENCES archive_imports(run_id), record_id INTEGER NOT NULL REFERENCES archive_records(id),
            snapshot_sha256 TEXT NOT NULL, PRIMARY KEY(run_id,record_id))""")
        db.execute('PRAGMA user_version=1')


def import_plan(path, plan, snapshots, *, current_snapshot=None):
    if (plan.get('format') != 'lyci-memory-import-plan' or plan.get('version') != 1
            or plan.get('privacy') != 'private'):
        raise ValueError('Неверный план импорта')
    expected = make_plan(snapshots, user_id=plan['user_id'], current_snapshot=current_snapshot, selected=plan['selected'])
    if plan != expected:
        raise ValueError('План не соответствует проверенным входам')
    rows = {}
    for snapshot in snapshots:
        (_, batch), digest = _checked(snapshot, verify_legacy_snapshot)
        if digest not in {source['sha256'] for source in plan['sources']}:
            raise ValueError('Снимок изменился после проверки')
        for row in batch:
            rows[row['source_ref']] = (row, digest)
    run_id = sha(plan)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        try:
            _schema(db)
            previous = db.execute('SELECT imported,reused,plan_json FROM archive_imports WHERE run_id=?', (run_id,)).fetchone()
            if previous:
                if previous[2] != encoded(plan):
                    raise ValueError('Не совпал сохранённый план')
                db.rollback()
                return {'run_id': run_id, 'imported': previous[0], 'reused': previous[1], 'already_completed': True}
            imported, reused, items = 0, 0, []
            for ref in plan['selected']:
                row, snapshot_sha = rows[ref]
                record_sha = sha(row)
                existing = db.execute('SELECT id,record_sha256 FROM archive_records WHERE user_id=? AND source_ref=?',
                                      (plan['user_id'], ref)).fetchone()
                if existing:
                    if existing[1] != record_sha:
                        raise ValueError('Исходная запись изменилась: требуется отдельное решение')
                    record_id = existing[0]
                    reused += 1
                else:
                    parts = ref.split(':', 3)
                    if len(parts) != 4 or parts[0] != 'legacy' or not parts[1] or not parts[2]:
                        raise ValueError('Неверная ссылка источника')
                    result = db.execute("""INSERT INTO archive_records(user_id,source_ref,namespace,layer,text,record_json,record_sha256,verification)
                        VALUES(?,?,?,?,?,?,?,'legacy_unverified')""",
                        (plan['user_id'], ref, parts[1], row['layer'], row['text'], encoded(row), record_sha))
                    record_id = result.lastrowid
                    imported += 1
                items.append((run_id, record_id, snapshot_sha))
            db.execute('INSERT INTO archive_imports(run_id,user_id,plan_json,imported,reused) VALUES(?,?,?,?,?)',
                       (run_id, plan['user_id'], encoded(plan), imported, reused))
            db.executemany('INSERT INTO archive_import_items VALUES(?,?,?)', items)
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return {'run_id': run_id, 'imported': imported, 'reused': reused, 'already_completed': False}


def validate_vector(vector, dimensions):
    if (not isinstance(vector, list) or len(vector) != dimensions
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector)
            or not math.isfinite(sum(v*v for v in vector)) or sum(v*v for v in vector) <= 0):
        raise ValueError('Неверный вектор архива')


def archive_snapshot(path, user_id, *, namespaces=('profile',)):
    if not namespaces:
        raise ValueError('Нужно явно выбрать namespace')
    with closing(_open_read(path)) as db:
        placeholders = ','.join('?' for _ in namespaces)
        rows = db.execute(f'SELECT * FROM archive_records WHERE user_id=? AND namespace IN ({placeholders}) ORDER BY id',
                          (user_id, *namespaces)).fetchall()
        result = []
        for row in rows:
            record = json.loads(row['record_json'])
            if (sha(record) != row['record_sha256'] or record['source_ref'] != row['source_ref']
                    or record['user_id'] != user_id or record['text'] != row['text']
                    or record['layer'] != row['layer'] or record['verification'] != 'legacy_unverified'
                    or record['source_ref'].split(':', 3)[1] != row['namespace']
                    or row['verification'] != 'legacy_unverified'):
                raise ValueError('Нарушена целостность архива')
            record['_archive_id'] = row['id']
            record['_record_sha256'] = row['record_sha256']
            record['_embedding'] = json.loads(row['embedding_json']) if row['embedding_json'] else None
            record['_embedding_model'] = json.loads(row['embedding_model_json']) if row['embedding_model_json'] else None
            if record['_embedding'] is not None:
                if (not record['_embedding_model'] or not row['embedding_text_sha256']
                        or hashlib.sha256(record['text'].encode()).hexdigest() != row['embedding_text_sha256']):
                    raise ValueError('Неверное происхождение вектора')
                validate_vector(record['_embedding'], record['_embedding_model']['dimensions'])
            result.append(record)
    return result


def verify_archive(path):
    with closing(_open_read(path)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('Повреждён архив памяти')
        owners = db.execute('SELECT DISTINCT user_id,namespace FROM archive_records').fetchall()
        runs = db.execute('SELECT run_id,plan_json,imported,reused FROM archive_imports').fetchall()
        for run in runs:
            plan = json.loads(run['plan_json'])
            if sha(plan) != run['run_id'] or len(plan['selected']) != run['imported'] + run['reused']:
                raise ValueError('Неверный журнал импорта')
            mapped = db.execute("""SELECT r.source_ref,r.user_id,i.snapshot_sha256 FROM archive_import_items i
                JOIN archive_records r ON r.id=i.record_id WHERE i.run_id=? ORDER BY r.source_ref""", (run['run_id'],)).fetchall()
            refs = [row[0] for row in mapped]
            if any(row[1] != plan['user_id'] or row[2] not in {source['sha256'] for source in plan['sources']} for row in mapped):
                raise ValueError('Неверное происхождение карты переноса')
            if refs != plan['selected']:
                raise ValueError('Не совпала карта переноса')
    records = []
    for owner, namespace in owners:
        records.extend(archive_snapshot(path, owner, namespaces=(namespace,)))
    return {'records': len(records), 'by_layer': dict(Counter(row['layer'] for row in records)),
            'indexed': sum(row['_embedding'] is not None for row in records), 'imports': len(runs)}


def backup_archive(source, destination):
    expected = verify_archive(source)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb'):
        pass
    with closing(_open_read(source)) as original, closing(sqlite3.connect(destination)) as restored:
        original.backup(restored)
    if verify_archive(destination) != expected:
        raise ValueError('Восстановленная копия не совпала')
    return expected


def recover_archive(path):
    """Explicit local SQLite journal recovery, never a replay of import rows."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=rw', uri=True, timeout=15)) as db:
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('Неизвестный формат архива')
        db.execute('SELECT count(*) FROM archive_imports').fetchone()
    return verify_archive(path)


def model_identity(model_path, name, dimensions):
    model_path = Path(model_path).resolve(strict=True)
    files = sorted(p for p in model_path.rglob('*') if p.is_file() and p.suffix in {'.json', '.txt', '.bin', '.safetensors', '.model'})
    if not any(p.suffix in {'.bin', '.safetensors'} for p in files):
        raise ValueError('Локальные веса модели не найдены')
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(model_path).as_posix().encode())
        with path.open('rb') as stream:
            digest.update(hashlib.file_digest(stream, 'sha256').digest())
    return {'name': name, 'dimensions': dimensions, 'fingerprint': digest.hexdigest()}


async def reindex_archive(path, encoder, identity, *, user_id=1, namespaces=('profile',), batch_size=32):
    if (not identity.get('name') or not identity.get('fingerprint') or identity.get('dimensions', 0) < 1
            or batch_size < 1):
        raise ValueError('Нужны подлинные сведения о модели и размер пакета')
    rows = archive_snapshot(path, user_id, namespaces=namespaces)
    pending = [row for row in rows if row['_embedding_model'] != identity or row['_embedding'] is None]
    indexed = 0
    for start in range(0, len(pending), batch_size):
        batch = pending[start:start+batch_size]
        vectors = await encoder.embed([row['text'] for row in batch])
        if len(vectors) != len(batch):
            raise ValueError('Кодировщик вернул неполный пакет')
        for vector in vectors:
            validate_vector(vector, identity['dimensions'])
        with closing(sqlite3.connect(path, timeout=15)) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                for row, vector in zip(batch, vectors, strict=True):
                    result = db.execute("""UPDATE archive_records SET embedding_json=?,embedding_model_json=?,embedding_text_sha256=?
                        WHERE id=? AND user_id=? AND record_sha256=? AND text=?""",
                        (encoded(vector), encoded(identity), hashlib.sha256(row['text'].encode()).hexdigest(),
                         row['_archive_id'], user_id, row['_record_sha256'], row['text']))
                    if result.rowcount != 1:
                        raise ValueError('Запись изменилась во время переиндексации')
                db.commit()
            except BaseException:
                db.rollback()
                raise
        indexed += len(batch)
    return {'indexed': indexed, 'unchanged': len(rows)-len(pending)}
