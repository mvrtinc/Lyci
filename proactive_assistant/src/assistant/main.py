"""CLI-точка входа: диалог с ассистентом + проактивные триггеры.

Запуск:  python -m assistant.main
Команды в REPL:
    /goals            — реестр целей
    /morning          — запустить утреннюю проверку вручную
    /digest           — запустить дайджест вручную
    /stale            — запустить staleness-скан
    /hitl <id> yes|no — решить HITL-заявку
    /event <имя> <json> — опубликовать событие
    /exit             — выход
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

# Позволяем запускать из корня пакета без установки (python -m assistant.main)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant.app import create_assistant  # noqa: E402
from assistant.logging_setup import metrics, setup_logging  # noqa: E402

log = logging.getLogger("main")


async def _print_result(result) -> None:
    prefix = {
        "silent": "[тихо]",
        "do_and_notify": "[сделано]",
        "ask": "[вопрос]",
        "defer": "[отложено]",
    }.get(result.mode, "")
    if result.blocked_reason:
        print(f"  {prefix} заблокировано: {result.blocked_reason}")
    elif result.reply:
        print(f"  {prefix} {result.reply}")
    else:
        print(f"  {prefix} (без ответа)")
    if result.rationale:
        print(f"    rationale: {result.rationale}")


async def repl() -> None:
    assistant = await create_assistant()
    user_id = 1
    print("Ассистент запущен. Команды: /goals /morning /digest /stale /hitl /event /exit")
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "\nвы> ")
            except (EOFError, KeyboardInterrupt):
                break
            line = line.strip()
            if not line:
                continue
            if line == "/exit":
                break
            elif line == "/goals":
                goals = await assistant.orchestrator.goals.list(user_id, include_done=True)
                for g in goals:
                    print(f"  #{g.id} [{g.status}, P{g.priority}] {g.title}")
            elif line == "/morning":
                await assistant.fire("morning_check")
            elif line == "/digest":
                await assistant.fire("weekly_digest")
            elif line == "/stale":
                await assistant.fire("staleness_scan")
            elif line.startswith("/hitl "):
                _, req_id, verdict = line.split()
                res = await assistant.resolve_hitl(int(req_id), verdict == "yes", user_id=user_id)
                print(f"  {json.dumps(res, ensure_ascii=False)}")
            elif line.startswith("/event "):
                parts = line.split(" ", 2)
                payload = json.loads(parts[2]) if len(parts) > 2 else {}
                await assistant.publish_event(parts[1], payload)
                print("  событие опубликовано")
            else:
                result = await assistant.handle(line, user_id=user_id)
                await _print_result(result)
    finally:
        await assistant.shutdown()
        print("Метрики:", metrics.dump())


def main() -> None:
    setup_logging()
    if not os.environ.get("ASSISTANT_DATABASE_URL"):
        print("Задайте ASSISTANT_DATABASE_URL (см. .env.example)", file=sys.stderr)
        sys.exit(1)
    asyncio.run(repl())


if __name__ == "__main__":
    main()
