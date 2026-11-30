"""Провайдер LLM через локальный opencode-cli (бесплатные модели Zen).

Почему: в системе нет API-ключей OpenAI/Anthropic, а opencode-cli уже
авторизован сессией десктопного приложения — ключ не нужен.

Ограничения (осознанные):
- только текст (function calling недоступен) — инструменты наш оркестратор
  вызывает сам, не отдавая их LLM;
- дневной лимит бесплатных моделей общий с OpenCode-приложением;
- холодный старт CLI: первый вызов медленнее последующих.

Провайдер подчиняется интерфейсу ChatLLM (см. llm/base.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..config import LLMConfig
from ..llm.client import extract_json
from ..logging_setup import metrics

log = logging.getLogger(__name__)

# Запрет всех инструментов: наш ассистент — не coding agent, права на
# файлы/шелл через opencode ему не нужны (изоляция среды, ТЗ по безопасности)
_HARDENED_CONFIG = json.dumps(
    {"permissions": [{"action": "*", "resource": "*", "effect": "deny"}], "experimental": {}}
)


class OpencodeCLIError(RuntimeError):
    """Ошибка вызова opencode CLI (лимит, нет CLI, сбой)."""


def _candidate_cli_paths() -> list[Path]:
    local = os.environ.get("LOCALAPPDATA", "")
    appdata = os.environ.get("APPDATA", "")
    paths: list[Path] = []
    if local:
        paths.append(Path(local) / "Programs" / "@opencode-aidesktop" / "resources" / "opencode-cli.exe")
        paths.append(Path(local) / "Programs" / "opencode" / "resources" / "opencode-cli.exe")
    if appdata:
        paths.append(Path(appdata) / "npm" / "opencode.cmd")
    return paths


def find_opencode_cli(explicit: str = "") -> str | None:
    """Найти исполняемый файл opencode CLI (путь из env или стандартные места)."""
    explicit = (explicit or "").strip()
    if explicit and Path(explicit).exists():
        return explicit
    which = shutil.which("opencode")
    if which:
        return which
    for candidate in _candidate_cli_paths():
        if candidate.exists():
            return str(candidate)
    return None


def _normalize_model(model: str) -> str:
    model = (model or "").strip()
    if not model:
        return "opencode/mimo-v2.6-flash-free"
    return model if "/" in model else f"opencode/{model}"


class OpencodeCLIChat:
    """Текстовые ответы через `opencode run --format json`."""

    def __init__(self, cfg: LLMConfig, *, cli_path: str = "", timeout_s: float = 300.0) -> None:
        self.cfg = cfg
        self.model = _normalize_model(cfg.model)
        self._cli = find_opencode_cli(cli_path)
        self._timeout = max(float(cfg.timeout_s), timeout_s)

    async def aclose(self) -> None:
        pass  # состояние не держим

    async def chat(self, system: str, user: str, **kw: Any) -> str:
        """Один вызов CLI. `opencode run` не различает роли — склеиваем
        системный инструктаж и реплику пользователя в один промпт."""
        if not self._cli:
            raise OpencodeCLIError(
                "opencode CLI не найден. Укажи путь в переменной OPENCODE_CLI_PATH."
            )
        prompt = f"{system.strip()}\n\n---\n\n{user.strip()}"
        return await asyncio.to_thread(self._run_cli, prompt)

    async def chat_json(self, system: str, user: str, **kw: Any) -> Any:
        """chat() с гарантированным разбором JSON (терпимы к code-fences)."""
        return extract_json(await self.chat(system, user))

    def _run_cli(self, prompt: str) -> str:
        env = dict(os.environ)
        env["OPENCODE_CONFIG_CONTENT"] = _HARDENED_CONFIG
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
        if env.get("OPENCODE_CLI_PATH"):
            env.pop("OPENCODE_CLI_PATH")  # уже найден, не мешаем CLI

        base_cmd = [self._cli, "run", "--format", "json", "--model", self.model, prompt]
        # Сначала пробуем фоновый сервис (быстрее), потом приватный сервер.
        # --standalone — глобальный флаг opencode: идёт ДО пути к CLI
        # (иначе subprocess пытается запустить несуществующий файл
        # "--standalone" и падает с WinError 2)
        attempts = [base_cmd, ["--standalone", *base_cmd]]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        last_error = ""

        for attempt, cmd in enumerate(attempts):
            mode = "standalone" if attempt else "service"
            try:
                result = subprocess.run(  # noqa: S603
                    cmd,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=env, cwd=tempfile.gettempdir(), timeout=self._timeout,
                    creationflags=creationflags,
                )
            except subprocess.TimeoutExpired as exc:
                metrics.incr("llm.opencode_timeout")
                raise OpencodeCLIError(
                    f"opencode не ответил за {self._timeout:.0f} секунд"
                ) from exc
            except OSError as exc:
                raise OpencodeCLIError(f"Не удалось запустить opencode: {exc}") from exc

            if result.returncode == 0:
                answer = self._parse_events(result.stdout)
                if answer:
                    metrics.incr("llm.opencode_calls")
                    return answer
                last_error = "opencode вернул пустой ответ"
                log.warning("opencode (%s): пустой ответ, stderr=%r", mode, (result.stderr or "")[:300])
                continue

            # opencode мог объяснить причину JSON-событием error (лимит, модель)
            parsed = self._parse_error(result.stdout or "")
            stderr_tail = (result.stderr or "").strip()[:500]
            last_error = parsed or stderr_tail or f"код {result.returncode}"
            log.warning(
                "opencode (%s) завершился с кодом %d: %s | stderr=%r",
                mode, result.returncode, last_error, stderr_tail,
            )
            if parsed:
                break  # внятная причина от opencode — повтор не поможет

        metrics.incr("llm.opencode_errors")
        raise OpencodeCLIError(f"opencode: {last_error}")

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

    @staticmethod
    def _parse_events(stdout: str) -> str:
        """Собрать текстовый ответ из JSON-событий `opencode run --format json`."""
        chunks: list[str] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "text":
                text = (event.get("part") or {}).get("text") or ""
                if text:
                    chunks.append(text)
        return "".join(chunks).strip()
