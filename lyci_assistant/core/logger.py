# ============================================================
# Логирование
# ============================================================

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from config import LOG_LEVEL, ensure_directories
from core.security import RedactingFormatter, redact


def _install_excepthooks(logger: logging.Logger, log_file: Path) -> None:
    """Необработанные исключения — в lucy.log, в консоль — одна строка.

    Без этого трейсбек из Qt-слота или фонового потока уходит в stderr мимо
    логгера: в консоли «огромный стек ошибок», в файле лога — ничего.
    Python-исключения в слотах Qt вызывают sys.excepthook, в потоках —
    threading.excepthook; перехватываем оба.
    """
    # Отдельный логгер на том же файле-обработчике: propagate=False, чтобы
    # трейсбек не дублировался в консоль через обработчик логгера "lucy".
    uncaught = logging.getLogger("lucy.uncaught")
    uncaught.setLevel(logging.ERROR)
    uncaught.propagate = False
    for handler in logger.handlers:
        if isinstance(handler, logging.FileHandler):
            if handler not in uncaught.handlers:
                uncaught.addHandler(handler)
            break

    previous_hook = sys.excepthook

    def _hook(exc_type, exc_value, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc_value, tb)
            return
        uncaught.critical("Необработанное исключение", exc_info=(exc_type, exc_value, tb))
        print(
            redact(f"[Люси] сбой: {exc_type.__name__}: {exc_value} "
                   f"— подробности в {log_file}"),
            file=sys.stderr,
            flush=True,
        )

    def _thread_hook(args) -> None:
        _hook(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _hook
    threading.excepthook = _thread_hook


def setup_logging(log_file: Path) -> logging.Logger:
    ensure_directories()
    logger = logging.getLogger("lucy")
    if logger.handlers:
        return logger

    logger.setLevel(getattr(logging, LOG_LEVEL.upper(), logging.INFO))
    formatter = RedactingFormatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Ротация: лог не растёт бесконечно (2 МБ x 5 копий)
    file_handler = RotatingFileHandler(
        log_file, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # Uvicorn повторно журналирует исключения ASGI после ответа обработчика.
    # Его traceback должен проходить ту же фильтрацию.
    uvicorn_logger = logging.getLogger("uvicorn.error")
    uvicorn_logger.handlers = list(logger.handlers)
    uvicorn_logger.propagate = False

    _install_excepthooks(logger, log_file)

    return logger
