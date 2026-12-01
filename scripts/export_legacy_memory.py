"""Private export of old memory stores. Does not import or alter working data."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'proactive_assistant/src'))
from assistant.memory.legacy import LegacyMemoryAdapter, export_legacy_snapshot, restore_legacy_snapshot  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True, type=Path)
    parser.add_argument('--memory-dir', type=Path, help='Override memory_system/data for older source layouts')
    parser.add_argument('--destination', required=True, type=Path)
    parser.add_argument('--namespace', default='profile')
    parser.add_argument('--user-id', type=int, default=1)
    parser.add_argument('--restore-check', type=Path, help='Verify restoration into a new directory')
    args = parser.parse_args()
    if not args.profile.is_dir():
        parser.error('Папка профиля не существует')
    if args.restore_check and args.restore_check.exists():
        parser.error('Для проверки восстановления нужна новая папка')
    adapter = LegacyMemoryAdapter.from_profile(args.profile, owner_id=args.user_id, namespace=args.namespace)
    if args.memory_dir:
        adapter.memory_dir = args.memory_dir
    manifest = export_legacy_snapshot(adapter, args.user_id, args.destination)
    if args.restore_check:
        assert restore_legacy_snapshot(args.destination, args.restore_check) == manifest
    print(json.dumps({'records': manifest['records'], 'by_layer': manifest['by_layer'],
                      'sha256': manifest['sha256'], 'destination': str(args.destination)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
