"""Private verified memory archive: plan, apply, index, verify and backup."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'proactive_assistant/src'))
from assistant.memory.archive import make_plan, import_plan, reindex_archive, model_identity, verify_archive, backup_archive, recover_archive  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('plan', 'apply'):
        child = commands.add_parser(name)
        child.add_argument('--legacy', type=Path, action='append', required=True)
        child.add_argument('--current', type=Path)
        if name == 'plan':
            child.add_argument('--user-id', type=int, default=1)
            child.add_argument('--destination', type=Path, required=True)
            child.add_argument('--selected', type=Path, help='Optional private JSON array of selected source_ref values')
        else:
            child.add_argument('--plan', type=Path, required=True)
            child.add_argument('--database', type=Path, required=True)
    for name in ('index', 'verify', 'backup', 'recover'):
        child = commands.add_parser(name)
        child.add_argument('--database', type=Path, required=True)
        if name == 'backup':
            child.add_argument('--destination', type=Path, required=True)
        if name == 'index':
            child.add_argument('--model-dir', type=Path, required=True)
            child.add_argument('--model-name', required=True)
            child.add_argument('--dimensions', type=int, required=True)
            child.add_argument('--user-id', type=int, default=1)
            child.add_argument('--namespace', action='append')
    args = parser.parse_args()
    try:
        if args.command == 'plan':
            selected = json.loads(args.selected.read_text(encoding='utf-8')) if args.selected else None
            plan = make_plan(args.legacy, user_id=args.user_id, current_snapshot=args.current, selected=selected)
            args.destination.parent.mkdir(parents=True, exist_ok=True)
            with args.destination.open('x', encoding='utf-8') as output:
                json.dump(plan, output, ensure_ascii=False, indent=2)
            result = {'selected': len(plan['selected']), 'excluded': len(plan['excluded'])}
        elif args.command == 'apply':
            plan = json.loads(args.plan.read_text(encoding='utf-8'))
            result = import_plan(args.database, plan, args.legacy, current_snapshot=args.current)
        elif args.command == 'verify':
            result = verify_archive(args.database)
        elif args.command == 'recover':
            result = recover_archive(args.database)
        elif args.command == 'backup':
            result = backup_archive(args.database, args.destination)
        else:
            os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
            from assistant.config import LLMConfig
            from assistant.llm.local_embedding import LocalEmbedding
            identity = model_identity(args.model_dir, args.model_name, args.dimensions)
            encoder = LocalEmbedding(LLMConfig(provider='local', model=str(args.model_dir), dimensions=args.dimensions))

            async def index():
                try:
                    return await reindex_archive(args.database, encoder, identity, user_id=args.user_id,
                                                 namespaces=tuple(args.namespace or ['profile']))
                finally:
                    await encoder.aclose()
            result = asyncio.run(index())
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        parser.exit(2, f'Операция не завершена ({type(error).__name__}). Проверьте журнал архива; неизвестную запись не повторять автоматически.\n')


if __name__ == '__main__':
    main()
