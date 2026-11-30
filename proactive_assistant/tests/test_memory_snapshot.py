"""A private export must reject corruption before creating a restored folder."""
import hashlib
import json
from zipfile import ZipFile

import pytest

from assistant.memory.snapshot import export_snapshot, verify_snapshot, restore_snapshot_files


def snapshot(path, *, member='files/0/dialogue.jsonl', data=b'private', checksum=None, extra=False):
    records = b''
    manifest = {'version': 1, 'privacy': 'private', 'user_id': 1, 'records': 0,
                'records_sha256': hashlib.sha256(records).hexdigest(),
                'files': [{'member': member, 'source_ref': 'dialogue:dialogue.jsonl',
                           'size': len(data), 'sha256': checksum or hashlib.sha256(data).hexdigest()}]}
    with ZipFile(path, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
        archive.writestr('records.jsonl', records)
        archive.writestr(member, data)
        if extra:
            archive.writestr('unlisted', b'something')


@pytest.mark.parametrize('member', ['files/../../outside', '/absolute', 'files/0/C:outside', 'files/0/..\\outside'])
def test_restore_rejects_paths_before_creating_destination(tmp_path, member):
    path = tmp_path / 'memory.zip'
    snapshot(path, member=member)
    with pytest.raises(ValueError):
        restore_snapshot_files(path, tmp_path / 'restore')
    assert not (tmp_path / 'restore').exists()


def test_restore_rejects_corrupted_content_and_unlisted_files(tmp_path):
    for arguments in ({'checksum': '0' * 64}, {'extra': True}):
        path = tmp_path / 'memory.zip'
        snapshot(path, **arguments)
        with pytest.raises(ValueError):
            restore_snapshot_files(path, tmp_path / 'restore')
        assert not (tmp_path / 'restore').exists()


def test_restore_does_not_overwrite_existing_directory(tmp_path):
    path = tmp_path / 'memory.zip'
    snapshot(path)
    destination = tmp_path / 'existing'
    destination.mkdir()
    (destination / 'original').write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        restore_snapshot_files(path, destination)
    assert (destination / 'original').read_bytes() == b'keep'
    assert not (destination / 'files').exists()


@pytest.mark.asyncio
async def test_export_rejects_destination_inside_source_before_reading_database(tmp_path):
    with pytest.raises(ValueError, match='вне источников'):
        await export_snapshot(None, 1, {'memory': tmp_path}, tmp_path / 'memory.zip')
    assert not (tmp_path / 'memory.zip').exists()


def test_valid_snapshot_has_matching_owner_count_and_raw_file(tmp_path):
    path = tmp_path / 'memory.zip'
    snapshot(path)
    manifest, records = verify_snapshot(path)
    assert manifest['user_id'] == 1 and records == []
    restore_snapshot_files(path, tmp_path / 'restored')
    assert (tmp_path / 'restored/files/0/dialogue.jsonl').read_bytes() == b'private'
