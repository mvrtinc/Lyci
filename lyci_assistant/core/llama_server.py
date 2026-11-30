# ============================================================
# Локальный LLM-сервер (llama.cpp) — без облака и дневных лимитов
# ============================================================
"""Автозапуск `llama-server`: OpenAI-совместимый API на localhost.

Зачем: облачная LLM (opencode) зависит от дневного лимита и сети, а локальная
модель на Vulkan (Radeon RX 550) отвечает за 7-8 секунд и доступна всегда.

Сервер НЕ останавливается при выходе из Люси: модель грузится ~20 секунд,
поэтому держать его «всегда в доступе» дешевле, чем грузить каждый раз.
Остановить вручную: закрыть процесс llama-server.exe (Диспетчер задач).

Зависимости опциональны: если файлы llama.cpp не найдены — `ensure_started()`
возвращает False, а вызывающая сторона переключается на запасной провайдер.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

logger = logging.getLogger("lucy.llama")

# Слоты (параллельные сессии): 1 — ответы пользователя, 2 — OODA-цикл
# проактивного движка. 16384 / 2 слота = 8192 на слот: Люсин системный
# промпт с RAG и историей — до ~5.4 тыс. токенов, нужен запас.
_CONTEXT_LEN = 16384
_SLOTS = 2
_THREADS = 8          # 4 ядра / 8 потоков Nehalem
_BATCH = 2048         # большой batch ускоряет разбор длинного промпта в ~2 раза
_STARTUP_TIMEOUT_S = 120.0
_POLL_INTERVAL_S = 0.5


def is_local_endpoint(config) -> bool:
    """Настроен ли OpenAI-совместимый провайдер на localhost."""
    if config.llm_provider.strip().lower() != "openai_compat":
        return False
    base = (config.qwen_base_url or "").strip().lower()
    return base.startswith(("http://127.0.0.1", "http://localhost"))


def _candidate_dirs(config) -> list[Path]:
    """Кандидаты на папку установки llama.cpp (первый найденный выигрывает)."""
    dirs: list[Path] = []
    for raw in (
        getattr(config, "llama_server_dir", ""),
        os.environ.get("LLAMA_HOME", ""),
    ):
        if (raw or "").strip():
            dirs.append(Path(str(raw).strip()))
    home = Path.home()
    dirs.append(home / "llama.cpp")
    dirs.append(Path(r"C:\llama.cpp"))
    return dirs


def find_server_and_model(config) -> tuple[Path, Path] | None:
    """Найти (llama-server.exe, модель .gguf); Vulkan-сборка важнее — GPU быстрее CPU в 8 раз."""
    for directory in _candidate_dirs(config):
        if not directory.is_dir():
            continue
        # Vulkan-сборка ускоряет инференс на RX 550 в 8 раз (без неё ~1.3 ток/с)
        for exe in (directory / "vulkan" / "llama-server.exe", directory / "llama-server.exe"):
            if not exe.exists():
                continue
            model = Path(str(getattr(config, "llama_model_path", "") or "").strip())
            if not model.is_file():
                models_dir = directory / "models"
                ggufs = sorted(models_dir.glob("*.gguf")) if models_dir.is_dir() else []
                if not ggufs:
                    return None  # exe есть, модели нет — дальше искать бессмысленно
                model = ggufs[0]
            return exe, model
    return None


class LLAMAServer:
    """Поднимает и проверяет локальный llama-server."""

    def __init__(self, config):
        self.config = config
        self._port = int(getattr(config, "llama_port", 8080) or 8080)
        self._process: subprocess.Popen | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}/v1"

    def health(self, timeout_s: float = 2.0) -> bool:
        """Сервер отвечает? (1 HTTP-запрос, работает и с чужим запущенным сервером)."""
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self._port}/health", timeout=timeout_s
            ) as response:
                return json.loads(response.read().decode("utf-8")).get("status") == "ok"
        except (urllib.error.URLError, ValueError, OSError):
            return False

    def ensure_started(self, timeout_s: float = _STARTUP_TIMEOUT_S) -> bool:
        """Гарантировать работающий сервер.

        True — API доступен (уже был запущен или поднят здесь). False — файлы
        llama.cpp не найдены или сервер не стартовал; вызывающая сторона
        переключается на запасной LLM-провайдер.
        """
        if self.health(timeout_s=1.0):
            logger.info("llama-server уже запущен на порту %d", self._port)
            return True

        found = find_server_and_model(self.config)
        if found is None:
            logger.warning(
                "Локальная LLM недоступна: llama-server/model не найдены "
                "(ищем в %s, задайте llama_server_dir в config.json)",
                ", ".join(str(p) for p in _candidate_dirs(self.config)),
            )
            return False
        exe, model = found
        alias = (self.config.model or "local").strip() or "local"
        cmd = [
            str(exe),
            "-m", str(model),
            "--host", "127.0.0.1", "--port", str(self._port),
            "-c", str(_CONTEXT_LEN), "-np", str(_SLOTS), "-t", str(_THREADS),
            "-b", str(_BATCH),
            "--alias", alias,      # имя модели в /v1/models (для списка в настройках)
            "--log-disable",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        logger.info(
            "Запускаю локальную LLM: %s (модель %s, загрузка ~20 секунд)",
            exe.name, model.name,
        )
        try:
            self._process = subprocess.Popen(  # noqa: S603
                cmd,
                cwd=str(exe.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
        except OSError as error:
            logger.error("Не удалось запустить llama-server: %s", error)
            return False

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.health(timeout_s=1.0):
                logger.info("Локальная LLM готова: %s", self.base_url)
                return True
            if self._process.poll() is not None:
                tail = ""
                if self._process.stderr is not None:
                    tail = self._process.stderr.read(2000).decode("utf-8", errors="replace")
                logger.error("llama-server завершился (код %s): %s", self._process.returncode, tail)
                return False
            time.sleep(_POLL_INTERVAL_S)

        logger.error("llama-server не готов за %.0f секунд", timeout_s)
        return False

    def stop(self, timeout_s: float = 10.0) -> None:
        """Остановить сервер, если его запустили мы (чужой процесс не трогаем)."""
        process = self._process
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout_s)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)
        self._process = None
        logger.info("llama-server остановлен")
