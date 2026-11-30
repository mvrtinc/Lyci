# ============================================================
# Обход SOCKS-прокси (zapret и др.) — urllib/httpx их не понимают
# ============================================================

from __future__ import annotations

import logging
import os

logger = logging.getLogger("lucy.network")


def _is_unsupported_proxy(value: str) -> bool:
    lower = (value or "").strip().lower()
    return lower.startswith(("socks4://", "socks5://", "socks://"))


def sanitize_proxy_env() -> list[str]:
    """
    Убрать SOCKS-прокси из переменных окружения процесса.

    Дополнительно ставится `NO_PROXY=*`: на Windows `urllib.request.getproxies()`
    при отсутствии proxy-переменных читает системный прокси из реестра
    (например `socks4://127.0.0.1:10808` от zapret) — и любой httpx-клиент
    без `trust_env=False` (Hugging Face, sentence-transformers, whisper)
    падает с `Unknown scheme for proxy URL`. VPN у Люси работает на уровне
    TUN, прокси ей не нужны.

    Возвращает список удалённых ключей.
    """
    removed: list[str] = []
    for key in list(os.environ):
        if "proxy" not in key.lower():
            continue
        if _is_unsupported_proxy(os.environ.get(key, "")):
            os.environ.pop(key, None)
            removed.append(key)
    if removed:
        logger.info(
            "SOCKS-прокси отключён для Люси (несовместим с STT/LLM): %s",
            ", ".join(removed),
        )
    # Без этой строки сторонние библиотеки подхватят системный SOCKS из реестра
    os.environ["NO_PROXY"] = "*"
    os.environ["no_proxy"] = "*"
    return removed
