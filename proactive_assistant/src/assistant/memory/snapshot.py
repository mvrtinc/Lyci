"""Portable private export; restoration is verified in an empty destination.

The exporter never edits a source or imports records into the live database.
PostgreSQL disaster recovery additionally uses the full pg_dump checkpoint.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import zipfile

TABLES = {'memory_facts': 'facts', 'episodes': 'episodes', 'documents': 'documents'}


async def export_snapshot(pool, user_id: int, local_sources: dict[str, Path], destination: Path):
    destination = Path(destination)
    for folder in local_sources.values():
        if destination.resolve().is_relative_to(Path(folder).resolve()):
            raise ValueError('Архив должен находиться вне источников памяти')
    records = []
    async with pool.acquire() as db:
        async with db.transaction(isolation='repeatable_read', readonly=True):
            for table, layer in TABLES.items():
                rows = await db.fetch(f'SELECT to_jsonb(t) AS payload FROM {table} t WHERE user_id=$1 ORDER BY id', user_id)
                for row in rows:
                    payload = row['payload']
                    if isinstance(payload, str):
                        payload = json.loads(payload)
                    records.append({'source_ref': f"postgres:{table}:{payload['id']}",
                                    'layer': layer, 'privacy': 'private', 'payload': payload})
    encoded = ''.join(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n' for row in records).encode('utf-8')
    manifest = {'version': 1, 'privacy': 'private', 'user_id': user_id, 'records': len(records),
                'records_sha256': hashlib.sha256(encoded).hexdigest(), 'files': [],
                'embedding_model': None}  # Never invent provenance for legacy vectors.
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation protects an earlier checkpoint from accidental replacement.
    with destination.open('xb') as output, zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('records.jsonl', encoded)
        for number, (label, folder) in enumerate(local_sources.items()):
            folder = Path(folder)
            if not folder.is_dir():
                continue
            if folder.is_symlink():
                raise ValueError('Источник памяти не должен быть ссылкой')
            for path in sorted(folder.rglob('*')):
                if path.is_symlink():
                    raise ValueError('Ссылка внутри источника памяти')
                if not path.is_file():
                    continue
                relative = path.relative_to(folder).as_posix()
                member = f'files/{number}/{relative}'
                content = path.read_bytes()
                digest = hashlib.sha256(content).hexdigest()
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    raise RuntimeError('Источник изменился во время экспорта')
                archive.writestr(member, content)
                manifest['files'].append({'member': member, 'source_ref': f'{label}:{relative}',
                                          'sha256': digest, 'size': len(content)})
        archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
    verify_snapshot(destination)
    return manifest


def verify_snapshot(path: Path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError('Повреждён архив памяти')
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('version') != 1 or manifest.get('privacy') != 'private':
            raise ValueError('Неизвестная версия снимка памяти')
        encoded = archive.read('records.jsonl')
        if hashlib.sha256(encoded).hexdigest() != manifest['records_sha256']:
            raise ValueError('Не совпала контрольная сумма записей')
        records = [json.loads(line) for line in encoded.decode('utf-8').splitlines() if line]
        if len(records) != manifest['records']:
            raise ValueError('Не совпало число записей')
        references = set()
        for row in records:
            ref = row['source_ref']
            payload = row['payload']
            if payload['user_id'] != manifest['user_id'] or ref in references or row.get('privacy') != 'private':
                raise ValueError('Неверный владелец или повтор source_ref')
            if not any(ref == f"postgres:{table}:{payload['id']}" and row['layer'] == layer for table, layer in TABLES.items()):
                raise ValueError('Неверный источник записи')
            references.add(ref)
        members = {'manifest.json', 'records.jsonl'}
        for item in manifest['files']:
            member = item['member']
            parts = PurePosixPath(member)
            if (parts.is_absolute() or '..' in parts.parts or '\\' in member
                    or ':' in member or not member.startswith('files/') or member in members):
                raise ValueError('Небезопасный путь в снимке')
            members.add(member)
            content = archive.read(member)
            if len(content) != item['size'] or hashlib.sha256(content).hexdigest() != item['sha256']:
                raise ValueError('Не совпала контрольная сумма файла')
        if len(archive.namelist()) != len(members) or set(archive.namelist()) != members:
            raise ValueError('Лишние или повторные файлы в архиве')
        return manifest, records


def restore_snapshot_files(path: Path, destination: Path):
    """Restore only into a new directory; never overwrite a user's live profile."""
    manifest, records = verify_snapshot(path)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(path) as archive:
        for item in manifest['files']:
            target = destination / item['member']
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as output:
                output.write(archive.read(item['member']))
        (destination / 'records.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in records), encoding='utf-8')
    for item in manifest['files']:
        if hashlib.sha256((destination / item['member']).read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Ошибка проверки восстановленного файла')
    return manifest
