# ============================================================
# Провайдер «OpenCode CLI» — LLM через локальный opencode (бесплатно)
# ============================================================
#
# Lucy запускает `opencode run` в неинтерактивном режиме с моделью
# opencode/*. Бесплатные модели Zen работают только внутри OpenCode
# (по HTTP API — 403), но локальный CLI авторизован сессией
# десктопного приложения, поэтому ключ не нужен.
#
# Ограничения:
# - инструменты (function calling) отключены — только текстовые ответы;
# - дневной лимит бесплатных моделей общий с OpenCode-приложением;
# - ответ идёт дольше, чем у прямого API (холодный старт CLI).
# ============================================================

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from config import AppConfig, DEFAULT_OPENCODE_MODELS

logger = logging.getLogger("lucy.opencode_cli")

# Отказ всех инструментов: голосовой ассистент — не coding agent,
# права на файлы/шелл через opencode ей не нужны
_HARDENED_CONFIG = json.dumps(
    {
        "permissions": [
            {"action": "*", "resource": "*", "effect": "deny"},
        ],
        "experimental": {},
    }
)

# Известные расположения CLI (десктопное приложение OpenCode)
def _candidate_cli_paths() -> list[Path]:
    paths: list[Path] = []
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        paths.append(Path(local) / "Programs" / "@opencode-aidesktop" / "resources" / "opencode-cli.exe")
        paths.append(Path(local) / "Programs" / "opencode" / "resources" / "opencode-cli.exe")
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        paths.append(Path(appdata) / "npm" / "opencode.cmd")
        paths.append(Path(appdata) / "npm" / "opencode.exe")
    home = Path.home()
    paths.append(home / ".opencode" / "bin" / "opencode.exe")
    return paths


def find_opencode_cli(explicit: str = "") -> str | None:
    """Найти исполняемый файл opencode CLI."""
    if explicit.strip():
        p = Path(explicit.strip())
        if p.exists():
            return str(p)
    which = shutil.which("opencode")
    if which:
        return which
    for candidate in _candidate_cli_paths():
        if candidate.exists():
            return str(candidate)
    return None


def default_opencode_models() -> list[str]:
    return [f"opencode/{name}" for name in DEFAULT_OPENCODE_MODELS]


def _normalize_model(model: str) -> str:
    model = (model or "").strip()
    if not model:
        return "opencode/mimo-v2.6-flash-free"
    if "/" not in model:
        return f"opencode/{model}"
    return model


class OpenCodeCLIError(RuntimeError):
    """Ошибка вызова opencode CLI (лимит, нет CLI, сбой запуска)."""


class OpenCodeCLIProvider:
    """Текстовые ответы через локальный `opencode run`."""

    def __init__(self, config: AppConfig):
        self.config = config
        self._unavailable_reason: str | None = None

    def reset(self) -> None:
        self._unavailable_reason = None

    def check_available(self) -> tuple[bool, str]:
        """CLI найден и запускаем? Возвращает (ok, причина)."""
        cli = find_opencode_cli(getattr(self.config, "opencode_cli_path", ""))
        if not cli:
            return False, (
                "opencode CLI не найден. Установи OpenCode или укажи путь "
                "в переменной окружения OPENCODE_CLI_PATH."
            )
        return True, cli

    # -------------------------------------------------- построение промпта

    def _build_prompt(self, messages: list[dict]) -> str:
        """Полный контекст одним сообщением: opencode run не умеет system-роль."""
        parts: list[str] = []
        dialogue: list[str] = []
        for item in messages:
            role = item.get("role", "")
            content = (item.get("content") or "").strip()
            if not content:
                continue
            if role == "system":
                parts.append(content)
            elif role == "user":
                dialogue.append(f"Пользователь: {content}")
            elif role == "assistant":
                dialogue.append(f"Люси: {content}")
        if dialogue:
            parts.append("Ход диалога (последние реплики):\n" + "\n".join(dialogue))
        return "\n\n".join(parts)

    # -------------------------------------------------- запуск CLI

    def _run_cli(self, prompt: str) -> str:
        ok, info = self.check_available()
        if not ok:
            raise OpenCodeCLIError(info)
        cli = info

        env = dict(os.environ)
        # Жёстко запрещаем инструменты и автообновления
        env["OPENCODE_CONFIG_CONTENT"] = _HARDENED_CONFIG
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"

        model = _normalize_model(self.config.model)
        # Агентские задачи opencode (запуск программ, скриншоты, файлы) идут
        # дольше 120 сек — успеваем дождаться ответа, а не теряем его
        timeout = max(float(self.config.timeout), 300.0)
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        base_cmd = [
            cli,
            "run",
            "--format",
            "json",
            "--model",
            model,
            prompt,
        ]

        # Пробуем подключиться к фоновому сервису (быстрее),
        # при неудаче — приватный сервер (--standalone — глобальный флаг
        # opencode, идёт ДО пути к CLI, см. `opencode --help`)
        attempts = [base_cmd, ["--standalone", *base_cmd]]
        last_error = ""
        for attempt, cmd in enumerate(attempts):
            mode = "standalone" if attempt else "service"
            try:
                result = subprocess.run(  # noqa: S603
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    cwd=tempfile.gettempdir(),
                    timeout=timeout,
                    creationflags=creationflags,
                )
            except subprocess.TimeoutExpired as error:
                raise OpenCodeCLIError(
                    f"opencode не ответил за {timeout:.0f} секунд"
                ) from error
            except OSError as error:
                raise OpenCodeCLIError(f"Не удалось запустить opencode: {error}") from error

            if result.returncode == 0:
                answer = self._parse_events(result.stdout)
                if answer:
                    return answer
                last_error = "opencode вернул пустой ответ"
                logger.warning("opencode (%s): пустой ответ, stderr=%r", mode, (result.stderr or "")[:300])
                continue

            # Ошибка: разбираем JSON-событие error из stdout; если его нет —
            # показываем stderr/код выхода, чтобы причина была видна в логе
            parsed = self._parse_error(result.stdout or "")
            stderr_tail = (result.stderr or "").strip()[:500]
            last_error = parsed or stderr_tail or f"opencode завершился с кодом {result.returncode}"
            logger.warning(
                "opencode (%s) завершился с кодом %d: %s | stderr=%r",
                mode,
                result.returncode,
                last_error,
                stderr_tail,
            )
            if parsed:
                # opencode сам объяснил причину (лимит, модель, права) —
                # повтор через --standalone не поможет и только замажет
                # внятный текст ошибкой WinError
                break

        raise OpenCodeCLIError(last_error or "opencode завершился с ошибкой")

    @staticmethod
    def _parse_events(stdout: str) -> str:
        """Собрать текстовые части из JSON-событий opencode run --format json."""
        chunks: list[str] = []
        for line in (stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "text":
                text = (event.get("part") or {}).get("text") or ""
                if text:
                    chunks.append(text)
        return "\n".join(chunks).strip()

    @staticmethod
    def _parse_error(stdout: str) -> str:
        """Достать человекочитаемую ошибку из события error (например, free-limit)."""
        for line in (stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "error":
                err = event.get("error") or {}
                message = err.get("message") or "неизвестная ошибка opencode"
                if err.get("type") == "provider.free-limit":
                    return (
                        "Исчерпан дневной лимит бесплатных моделей OpenCode. "
                        "Попробуй позже или подключи другую модель."
                    )
                return f"opencode: {message}"
        return ""

    # -------------------------------------------------- публичный API
    # (совместим с QwenProvider.complete)

    def complete(self, messages: list[dict], *, temperature: float | None = None) -> str:
        prompt = self._build_prompt(messages)
        logger.info("OpenCode CLI запрос (%d сообщений)", len(messages))
        return self._run_cli(prompt)

    def fetch_models(self) -> list[str]:
        return default_opencode_models()
