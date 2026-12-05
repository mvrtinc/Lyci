"""Read-only planning from verified private snapshots, never a live importer."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata
import zipfile

from .legacy import verify_legacy_snapshot
from .snapshot import verify_snapshot
from ..security import redact

MAX_RECORDS = 200_000


def normalized(text):
    # Do not discard punctuation, negation, dates or the difference е/ё.
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


def _checked(path, verify):
    path = Path(path)
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if (len(members) > 10_000 or sum(m.file_size for m in members) > 256 * 1024 * 1024
                or any(m.file_size > 128 * 1024 * 1024 for m in members)):
            raise ValueError('Снимок превышает лимит предварительного анализа')
    before = path.stat()
    result = verify(path)
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise ValueError('Снимок изменился во время проверки')
    return result, digest


def _claim(text, payload):
    """Only explicit triples or a narrow name pattern; never semantic truth."""
    if all(isinstance(payload.get(key), str) and payload[key].strip()
           for key in ('subject', 'predicate', 'value')):
        return (normalized(payload['subject']), normalized(payload['predicate'])), normalized(payload['value']), 'explicit_fields'
    match = re.fullmatch(r'(?:меня|пользователя) зовут ([^.!?\n]{1,80})[.!]?', text.strip(), re.I)
    if match:
        return ('user', 'name'), normalized(match[1]), 'name_pattern'
    return None


def preview_import(legacy_snapshots, *, user_id=1, current_snapshot=None, include_text=False):
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 1:
        raise ValueError('Неверный владелец отчёта')
    if not legacy_snapshots:
        raise ValueError('Нужен хотя бы один снимок старой памяти')
    sources, rows, current = [], [], []
    references, digests = set(), set()
    for path in legacy_snapshots:
        (manifest, batch), digest = _checked(path, verify_legacy_snapshot)
        if manifest['user_id'] != user_id:
            raise ValueError('Владелец снимка не совпадает с владельцем отчёта')
        if digest in digests:
            raise ValueError('Один снимок передан несколько раз')
        digests.add(digest)
        for row in batch:
            if row['source_ref'] in references:
                raise ValueError('Повтор source_ref между снимками: нужны разные namespace')
            references.add(row['source_ref'])
            if not isinstance(row['text'], str) or not isinstance(row['payload'], dict):
                raise ValueError('Неверный текст или метаданные записи')
            payload = row['payload']
            metadata = payload.get('metadata') if isinstance(payload.get('metadata'), dict) else {}
            declared = payload.get('user_id', metadata.get('user_id'))
            if declared is not None and str(declared) != str(user_id):
                raise ValueError('Чужой владелец внутри записи')
        rows.extend({**row, '_snapshot_sha256': digest} for row in batch)
        if len(rows) > MAX_RECORDS:
            raise ValueError('Слишком много записей для предварительного анализа')
        sources.append({'sha256': digest, 'records': len(batch), 'by_layer': manifest['by_layer'],
                        'namespaces': sorted({row['source_ref'].split(':', 2)[1] for row in batch})})
    target_info = None
    if current_snapshot is not None:
        (manifest, current), digest = _checked(current_snapshot, verify_snapshot)
        if manifest['user_id'] != user_id or len(current) > MAX_RECORDS:
            raise ValueError('Неверный владелец или размер текущего снимка')
        target_info = {'sha256': digest, 'records': len(current)}

    target_groups, targets, claims = defaultdict(list), [], defaultdict(list)
    skipped_targets = 0
    for row in current:
        payload = row['payload']
        if payload.get('superseded_by') is not None:
            skipped_targets += 1
            continue
        key_field = {'facts': 'fact', 'episodes': 'summary', 'documents': 'content'}[row['layer']]
        text = payload.get(key_field)
        if not isinstance(text, str) or not text.strip() or redact(text) != text:
            skipped_targets += 1
            continue
        key = (row['layer'], normalized(text))
        target_groups[key].append(row['source_ref'])
        if row['layer'] == 'facts' and (claim := _claim(text, payload)):
            slot, value, method = claim
            claims[slot].append((value, row['source_ref'], 'current', method))
    target_ids = {}
    for key, refs in target_groups.items():
        identifier = 'target-' + str(len(targets) + 1)
        targets.append({'id': identifier, 'layer': key[0], 'source_refs': refs})
        target_ids[key] = identifier

    entries, groups, semantic_review = [], defaultdict(list), 0
    for row in rows:
        text, payload = row['text'], row['payload']
        sensitive = redact(text) != text or redact(json.dumps(payload, ensure_ascii=False)) != json.dumps(payload, ensure_ascii=False)
        entry = {'source_ref': row['source_ref'], 'snapshot_sha256': row['_snapshot_sha256'],
                 'layer': row['layer'], 'kind': row['kind'],
                 'verification': 'legacy_unverified', 'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                 'disposition': 'review_required', 'reasons': [], 'embedding_model': None,
                 'requires_reembedding': bool(text.strip()), 'legacy_vector_present': bool(payload.get('embedding') or payload.get('vector'))}
        if not text.strip():
            entry.update(disposition='blocked_empty', requires_reembedding=False)
            entry['reasons'].append('missing_text')
        elif sensitive:
            entry.update(disposition='blocked_sensitive', requires_reembedding=False)
            entry['reasons'].append('sensitive_content')
        else:
            key = (row['layer'], normalized(text))
            groups[key].append(len(entries))
            if key in target_ids:
                entry.update(disposition='exact_target_match', target_group=target_ids[key], requires_reembedding=False)
                entry['reasons'].append('text_match_is_not_verified_truth')
            if row['layer'] == 'facts':
                claim = _claim(text, payload)
                if claim:
                    slot, value, method = claim
                    claims[slot].append((value, row['source_ref'], 'legacy', method))
                else:
                    semantic_review += 1
                entry['reasons'].append('fact_promotion_requires_review')
            else:
                entry['reasons'].append('archive_or_document_review')
        if include_text:
            entry['text_preview'] = redact(text)[:240]
        entries.append(entry)

    duplicates = []
    for (layer, _text), indexes in groups.items():
        if len(indexes) < 2:
            continue
        identifier = 'duplicate-' + str(len(duplicates) + 1)
        duplicates.append({'id': identifier, 'layer': layer, 'source_refs': [entries[i]['source_ref'] for i in indexes],
                           'policy': 'retain_provenance_no_automatic_merge'})
        for index in indexes:
            entries[index]['duplicate_group'] = identifier

    possible_conflicts = []
    for _slot, statements in claims.items():
        if len({value for value, *_ in statements}) < 2 or not any(origin == 'legacy' for _, _, origin, _ in statements):
            continue
        identifier = 'conflict-' + str(len(possible_conflicts) + 1)
        refs = {ref for _, ref, _, _ in statements}
        possible_conflicts.append({'id': identifier, 'source_refs': sorted(refs),
                                   'methods': sorted({method for _, _, _, method in statements}),
                                   'policy': 'possible_same_slot_change_not_proven_contradiction'})
        # Index once below; never build pairwise comparisons or duplicate text.
    conflict_ids = defaultdict(list)
    for conflict in possible_conflicts:
        for ref in conflict['source_refs']:
            conflict_ids[ref].append(conflict['id'])
    for entry in entries:
        if entry['source_ref'] in conflict_ids:
            entry['possible_conflicts'] = conflict_ids[entry['source_ref']]
            entry['reasons'].append('possible_value_change_requires_review')

    used_targets = {entry['target_group'] for entry in entries if 'target_group' in entry}
    return {'format': 'lyci-memory-import-preview', 'version': 1, 'privacy': 'private', 'user_id': user_id,
            'automatic_import': False, 'sources': sources, 'current_snapshot': target_info,
            'summary': {'legacy_records': len(entries), 'by_layer': dict(Counter(row['layer'] for row in rows)),
                        'dispositions': dict(Counter(entry['disposition'] for entry in entries)),
                        'duplicate_groups': len(duplicates), 'possible_conflict_groups': len(possible_conflicts),
                        'requires_reembedding': sum(entry['requires_reembedding'] for entry in entries),
                        'legacy_vectors_with_unknown_model': sum(entry['legacy_vector_present'] for entry in entries),
                        'unstructured_facts_requiring_semantic_review': semantic_review,
                        'current_records_excluded_from_comparison': skipped_targets},
            'records': entries, 'duplicates': duplicates, 'possible_conflicts': possible_conflicts,
            'target_matches': [group for group in targets if group['id'] in used_targets],
            'limitations': ['No live writes, automatic merge, fact promotion or vector reuse.',
                            'Exact text matching only; different episodes may legitimately share text.',
                            'Conflict candidates use explicit triples or a narrow Russian name pattern; other contradictions are not detected.',
                            'Snapshots are separate captures, not a simultaneous cross-store transaction.']}
