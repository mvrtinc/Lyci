"""Create a private read-only import report from verified memory ZIP snapshots."""
import argparse
import json
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'proactive_assistant/src'))
from assistant.memory.import_preview import preview_import  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--legacy', required=True, action='append', type=Path, help='Repeat for explicitly selected, separately namespaced snapshots')
    parser.add_argument('--current', type=Path, help='Verified canonical memory export; no live DB connection')
    parser.add_argument('--destination', required=True, type=Path)
    parser.add_argument('--user-id', type=int, default=1)
    parser.add_argument('--include-text', action='store_true', help='Add redacted text previews to the private report')
    args = parser.parse_args()
    if args.destination.exists():
        parser.error('Отчёт уже существует; укажите новое имя')
    try:
        report = preview_import(args.legacy, user_id=args.user_id, current_snapshot=args.current, include_text=args.include_text)
        encoded = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
        args.destination.parent.mkdir(parents=True, exist_ok=True)
        with args.destination.open('xb') as output:
            output.write(encoded)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, RuntimeError) as error:
        parser.exit(2, f'Не удалось создать отчёт ({type(error).__name__}). Источники не изменены.\n')
    # No texts, IDs, paths or private content in the console summary.
    print(json.dumps(report['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()
