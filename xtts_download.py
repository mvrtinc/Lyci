# ============================================================
# Скачивание XTTS v2 (обход проблем с прокси)
# ============================================================

import os
from contextlib import contextmanager

HF_REPO_ID = "coqui/XTTS-v2"

# Переменные прокси, которые ломают huggingface_hub (socks4 и т.п.)
PROXY_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "SOCKS_PROXY",
    "socks_proxy",
)


@contextmanager
def disable_proxy():
    """Временно отключает прокси для скачивания."""
    saved = {key: os.environ.pop(key) for key in PROXY_VARS if key in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def download_xtts_files(local_dir: str, on_status=None) -> None:
    """Скачивает модель XTTS v2 в указанную папку."""
    os.makedirs(local_dir, exist_ok=True)

    if on_status:
        on_status("Скачивание с Hugging Face (без прокси)...")
    else:
        print("Скачивание с Hugging Face (прокси отключён)...")

    with disable_proxy():
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id=HF_REPO_ID,
            local_dir=local_dir,
        )
