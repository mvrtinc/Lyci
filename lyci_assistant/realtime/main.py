# ============================================================
# Standalone-запуск realtime-режима
# ============================================================
"""Точка входа для отладки без GUI.

    cd lyci_assistant
    python -m realtime.main

GUI-приложение использует `RealtimeService` напрямую (см. `main.py`),
поэтому этот файл нужен для проверки звука и зрения в консоли.
"""

from __future__ import annotations

import logging
import signal
import sys
import time
from pathlib import Path

if __package__ in (None, ""):  # запуск как `python realtime/main.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from config import load_config  # noqa: E402
from core.assistant import LucyAssistant  # noqa: E402
from core.logger import setup_logging  # noqa: E402
from realtime.service import RealtimeService  # noqa: E402
from core.proxy_guard import sanitize_proxy_env  # noqa: E402

logger = logging.getLogger("lucy.realtime.main")


def main() -> int:
    sanitize_proxy_env()
    config = load_config()
    setup_logging(config.log_file)
    config.realtime_enabled = True

    assistant = LucyAssistant(config)
    assistant.on_status = lambda text: logger.info("Статус: %s", text)
    assistant.on_user_message = lambda text: logger.info("Пользователь: %s", text)
    assistant.on_assistant_message = lambda text: logger.info("Люси: %s", text)
    assistant.on_error = lambda text: logger.error("%s", text)

    service = RealtimeService(
        assistant,
        on_text=assistant.on_assistant_message,
        on_status=assistant.on_status,
        on_error=assistant.on_error,
    )

    def _stop(*_args) -> None:
        service.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    if not service.start():
        logger.error("Realtime-сервис не запустился")
        return 1
    logger.info("Realtime работает. Ctrl+C — выход.")
    try:
        while service.running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
        assistant.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
