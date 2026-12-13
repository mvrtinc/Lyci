"""Read-only adapters for old stores; legacy vectors are never queried or relabelled."""
from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote
import zipfile

from ..security import redact

STOP = set('что как это меня тебе тебя мне нам вам мы вы ты помнишь помню обо про расскажи пожалуйста было были есть где когда'.split())


def tokens(text):
    return set(re.findall(r'[\w]{3,}', str(text).casefold().replace('ё', 'е'))) - STOP


class LegacyMemoryAdapter:
    supports_embeddings = True

    def __init__(self, memory_dir, rag_dir, chroma_db=None, *, owner_id=1, namespace='profile',
                 archive_path=None, embedding_identity=None, archive_namespaces=None):
        if owner_id < 1 or not re.fullmatch(r'[\w-]{1,60}', namespace):
            raise ValueError('Неверный владелец или пространство источника')
        self.memory_dir, self.rag_dir = Path(memory_dir), Path(rag_dir)
        self.chroma_db = Path(chroma_db) if chroma_db else None
        self.owner_id, self.namespace = owner_id, namespace
        self.archive_path = Path(archive_path) if archive_path else None
        self.archive_namespaces = tuple(archive_namespaces) if archive_namespaces is not None else (namespace,)
        self.embedding_identity = embedding_identity
        self._running_reads = set()
        self._closing = False

    @classmethod
    def from_profile(cls, root, *, owner_id=1, namespace='profile'):
        root = Path(root)
        return cls(root/'memory_system/data', root/'databases', root/'chroma_db/chroma.sqlite3', owner_id=owner_id, namespace=namespace)

    def snapshot(self, user_id):
        if user_id != self.owner_id:
            return [], {'records': 0, 'by_layer': {}, 'degraded': []}
        if self.archive_path and self.archive_path.exists():
            from .archive import archive_snapshot
            records = archive_snapshot(self.archive_path, user_id, namespaces=self.archive_namespaces)
            return records, {'records': len(records), 'by_layer': dict(Counter(r['layer'] for r in records)),
                             'degraded': [], 'source': 'sqlite_archive'}
        records, degraded, refs = [], [], Counter()

        def append(store, identifier, layer, kind, text, payload):
            metadata = payload.get('metadata') if isinstance(payload.get('metadata'), dict) else {}
            declared_owner = payload.get('user_id', metadata.get('user_id'))
            if declared_owner is not None and str(declared_owner) != str(user_id):
                return
            if len(records) >= 100_000:
                raise ValueError('Превышен лимит записей источника')
            identifier = str(identifier) if identifier is not None else hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            base = f'legacy:{self.namespace}:{store}:' + quote(identifier, safe='')
            refs[base] += 1
            ref = base if refs[base] == 1 else base + ':duplicate:' + str(refs[base])
            confidence = payload.get('confidence')
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
                confidence = None
            records.append({'source_ref': ref, 'user_id': user_id, 'privacy': 'private', 'layer': layer,
                'kind': kind, 'text': text if isinstance(text, str) else '', 'confidence': confidence,
                'verification': 'legacy_unverified', 'embedding_model': None, 'payload': payload})

        def load(label, path, process):
            if not path.is_file():
                return
            initial, old_refs = len(records), refs.copy()
            try:
                before = path.stat()
                if before.st_size > 64 * 1024 * 1024:
                    raise ValueError('Источник превышает лимит чтения')
                content = path.read_text(encoding='utf-8-sig')
                after = path.stat()
                if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                    raise ValueError('Источник изменился во время чтения')
                process(content)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                del records[initial:]
                refs.clear()
                refs.update(old_refs)
                degraded.append(label)

        def wiki(content):
            rows = json.loads(content)
            if not isinstance(rows, list):
                raise ValueError('Неверный формат wiki')
            for row in rows:
                append('wiki', row.get('id'), 'facts', 'wiki_fact', row.get('text', ''), row)

        def graph(content):
            data = json.loads(content)
            adjacency = defaultdict(list)
            for edge in data.get('edges', data.get('links', [])):
                for identifier in {edge.get('source'), edge.get('target')}:
                    adjacency[identifier].append(edge)
            for row in data.get('nodes', []):
                edges = adjacency[row.get('id')]
                append('graph', row.get('id'), 'facts', 'graph_entity', row.get('text', ''), {**row, 'related_edges': edges})

        def timeline(content):
            for line in content.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                text = 'user: ' + str(row.get('user', '')) + '\nassistant: ' + str(row.get('assistant', ''))
                append('timeline', None, 'episodes', 'dialogue', text, row)

        load('wiki', self.memory_dir/'wiki.json', wiki)
        load('graph', self.memory_dir/'graph.json', graph)
        load('timeline', self.memory_dir/'timeline.jsonl', timeline)
        for folder, layer in (('user_memory', 'facts'), ('lucy_memory', 'facts'), ('lucy_experience', 'episodes')):
            def rag(content, folder=folder, layer=layer):
                rows = json.loads(content)
                if not isinstance(rows, list):
                    raise ValueError('Неверный формат RAG')
                for row in rows:
                    payload = {'text': row} if isinstance(row, str) else dict(row)
                    text = payload.get('text') or str(payload.get('question', '')) + '\n' + str(payload.get('answer', ''))
                    append('rag-' + folder, payload.get('id'), layer, 'experience' if layer == 'episodes' else 'rag_fact', text, payload)
            load('rag-' + folder, self.rag_dir/folder/('experiences.json' if layer == 'episodes' else 'facts.json'), rag)
        if self.chroma_db and self.chroma_db.is_file():
            initial = len(records)
            try:
                uri = self.chroma_db.resolve().as_uri() + '?mode=ro'
                with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as db:
                    db.execute('PRAGMA query_only=ON')
                    db.execute('BEGIN')
                    if db.execute('SELECT count(*) FROM embeddings').fetchone()[0] > 100_000:
                        raise ValueError('Chroma превышает лимит чтения')
                    rows = db.execute('''SELECT e.id,e.embedding_id,e.created_at,c.id,c.name,m.string_value
                        FROM embeddings e JOIN segments s ON s.id=e.segment_id
                        JOIN collections c ON c.id=s.collection
                        JOIN embedding_metadata m ON m.id=e.id AND m.key='chroma:document'
                        ORDER BY c.id,e.id''').fetchall()
                    metadata = defaultdict(dict)
                    for rowid, key, *values in db.execute('SELECT id,key,string_value,int_value,float_value,bool_value FROM embedding_metadata WHERE key<>?', ('chroma:document',)):
                        metadata[rowid][key] = next((v for v in values if v is not None), None)
                    for rowid, original_id, created, collection_id, name, text in rows:
                        meta = metadata[rowid]
                        layer = 'episodes' if name == 'lucy_experience' else 'facts' if name in {'user_memory', 'lucy_memory'} else 'documents'
                        append('chroma-' + collection_id, original_id, layer,
                            'chroma_document', text, {'id': original_id, 'collection': name, 'collection_id': collection_id,
                            'text': text, 'created_at': created, 'metadata': meta})
            except (sqlite3.Error, OSError, ValueError, TypeError):
                del records[initial:]
                degraded.append('chroma')
        return records, {'records': len(records), 'by_layer': dict(Counter(r['layer'] for r in records)), 'degraded': degraded}

    async def retrieve(self, query, user_id, *, recent=False, embedding=None):
        if self._closing:
            raise RuntimeError('Адаптер архива завершает работу')
        task = asyncio.create_task(asyncio.to_thread(self.snapshot, user_id))
        self._running_reads.add(task)
        try:
            records, report = await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
        finally:
            self._running_reads.discard(task)
        query_tokens = tokens(query)
        if embedding is not None:
            from .archive import validate_vector
            try:
                validate_vector(embedding, len(embedding))
            except (TypeError, ValueError):
                embedding = None
        candidates = []
        for record in records:
            if not record['text'] or redact(record['text']) != record['text']:
                continue
            overlap = len(query_tokens & tokens(record['text']))
            similarity = 0.
            vector = record.get('_embedding')
            if (not recent and embedding is not None and self.embedding_identity
                    and record.get('_embedding_model') == self.embedding_identity
                    and vector and len(vector) == len(embedding)):
                cosine = sum(a*b for a, b in zip(vector, embedding, strict=True)) / (
                    math.sqrt(sum(v*v for v in vector)) * math.sqrt(sum(v*v for v in embedding)))
                if cosine >= .25:
                    similarity = cosine
            if overlap or similarity or (recent and record['layer'] == 'episodes'):
                candidates.append((overlap + similarity, record))
        if recent:
            candidates = [(score, row) for score, row in candidates if row['layer'] == 'episodes']
            candidates.sort(key=lambda pair: str(pair[1]['payload'].get('timestamp', pair[1]['payload'].get('created_at', ''))), reverse=True)
        else:
            candidates.sort(key=lambda pair: pair[0], reverse=True)
        selected, seen = [], set()
        for _, record in candidates:
            key = ' '.join(record['text'].casefold().split())
            if key not in seen:
                seen.add(key)
                selected.append(record)
            if len(selected) >= 3:
                break
        return selected, report

    async def drain(self):
        self._closing = True
        reads = list(self._running_reads)
        if reads:
            await asyncio.gather(*(asyncio.shield(task) for task in reads), return_exceptions=True)


def export_legacy_snapshot(adapter, user_id, destination):
    if user_id != adapter.owner_id:
        raise PermissionError('Владелец источника не совпадает с владельцем экспорта')
    records, report = adapter.snapshot(user_id)
    if report['degraded']:
        raise ValueError('Неполный экспорт: недоступен источник ' + ', '.join(report['degraded']))
    destination = Path(destination)
    roots = [adapter.memory_dir, adapter.rag_dir] + ([adapter.chroma_db.parent] if adapter.chroma_db else [])
    if any(destination.resolve().is_relative_to(root.resolve()) for root in roots):
        raise ValueError('Экспорт должен находиться вне источников')
    encoded = ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + '\n' for row in records).encode('utf-8')
    manifest = {'format': 'lyci-legacy-memory', 'version': 1, 'user_id': user_id, 'privacy': 'private',
                'records': len(records), 'sha256': hashlib.sha256(encoded).hexdigest(), 'by_layer': report['by_layer']}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb') as output, zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('records.jsonl', encoded)
        archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
    verify_legacy_snapshot(destination)
    return manifest


def verify_legacy_snapshot(path):
    with zipfile.ZipFile(path) as archive:
        if sorted(archive.namelist()) != ['manifest.json', 'records.jsonl'] or any(i.file_size > 128*1024*1024 for i in archive.infolist()):
            raise ValueError('Неверный состав экспорта')
        manifest = json.loads(archive.read('manifest.json'))
        encoded = archive.read('records.jsonl')
        if manifest.get('format') != 'lyci-legacy-memory' or manifest.get('version') != 1 or manifest.get('privacy') != 'private':
            raise ValueError('Неверный формат экспорта')
        if hashlib.sha256(encoded).hexdigest() != manifest['sha256']:
            raise ValueError('Неверная контрольная сумма')
        rows = [json.loads(line) for line in encoded.decode('utf-8').splitlines() if line]
        refs = set()
        for row in rows:
            if (row['user_id'] != manifest['user_id'] or row['privacy'] != 'private' or not row['source_ref'].startswith('legacy:')
                    or row['source_ref'] in refs or row['layer'] not in {'facts', 'episodes', 'documents'} or row['embedding_model'] is not None
                    or row['verification'] != 'legacy_unverified'):
                raise ValueError('Неверная запись экспорта')
            refs.add(row['source_ref'])
        if len(rows) != manifest['records'] or dict(Counter(row['layer'] for row in rows)) != manifest['by_layer']:
            raise ValueError('Не совпало число записей')
        return manifest, rows


def restore_legacy_snapshot(path, destination):
    manifest, _ = verify_legacy_snapshot(path)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(path) as archive:
        encoded = archive.read('records.jsonl')
    (destination/'records.jsonl').write_bytes(encoded)
    if hashlib.sha256((destination/'records.jsonl').read_bytes()).hexdigest() != manifest['sha256']:
        raise ValueError('Ошибка проверки восстановленных записей')
    return manifest
