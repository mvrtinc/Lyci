"""Точка входа Lyci 2.0: backend Люси + HTTP/WebSocket API для Desktop UI.

Запуск:
    python lyci_assistant/server.py            # обычный режим
    python lyci_assistant/server.py --dev      # разрешить Vite (localhost:1420)
    python lyci_assistant/server.py --port 8765

Голосовой цикл (`LucyAssistant.start`) здесь НЕ запускается: микрофоном
управляет UI-кнопка (`/api/mic/listen`) или realtime-режим. Проактивный
движок стартует в фоне, как и раньше.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path


def _ensure_standard_streams() -> None:
    """Windowed Python exposes None; ML libraries still call isatty/write."""
    for name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, name, None) is None:
            stream = open(os.devnull, mode, encoding="utf-8", errors="replace")
            setattr(sys, name, stream)
            original = f"__{name}__"
            if getattr(sys, original, None) is None:
                setattr(sys, original, stream)


_ensure_standard_streams()

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))

os.environ.setdefault("TQDM_DISABLE", "1")

from config import load_config  # noqa: E402
from core.assistant import LucyAssistant  # noqa: E402
from core.llama_server import LLAMAServer, is_local_endpoint  # noqa: E402
from core.logger import setup_logging  # noqa: E402
from core.proxy_guard import sanitize_proxy_env  # noqa: E402

from api.app import create_app  # noqa: E402
from api.events import EventHub  # noqa: E402
from api.service import ApiService  # noqa: E402
from api.errors import PUBLIC_ERROR, report_error  # noqa: E402

logger = logging.getLogger("lucy.server")


def _runtime_path() -> Path:
    override = os.getenv("LYCI_RUNTIME_FILE", "").strip()
    if override:
        return Path(override)
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Lyci" / "runtime.json"


def _ui_dist() -> Path | None:
    default = Path(sys.executable).parent / "ui" if getattr(sys, "frozen", False) else _HERE.parent / "ui/dist"
    candidate = Path(os.getenv("LYCI_UI_DIST", str(default)))
    return candidate if (candidate / "index.html").exists() else None


def _free_port(preferred: int, host: str = "127.0.0.1") -> int:
    if not 1 <= preferred <= 65535:
        raise ValueError("Порт должен быть в диапазоне 1–65535")
    last = min(preferred + 19, 65535)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for port in range(preferred, last + 1):
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((host, port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"Нет свободного порта в диапазоне {preferred}–{last}")


def _write_runtime_file(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix="runtime-", suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
        json.dump(payload, file, ensure_ascii=False, indent=2)
    try:
        os.chmod(temporary, 0o600)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _remove_runtime_file(path: Path) -> None:
    try:
        owner = json.loads(path.read_text(encoding="utf-8"))
        if owner.get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def _bootstrap_llama(config) -> LLAMAServer | None:
    """Поднять локальную LLM так же, как это делает старый `main.py`."""
    local_server: LLAMAServer | None = None
    if is_local_endpoint(config):
        local_server = LLAMAServer(config)
        if local_server.ensure_started():
            config.qwen_base_url = f"http://127.0.0.1:{config.llama_port}/v1"
        else:
            logger.warning(
                "Локальная LLM недоступна — переключаюсь на запасной провайдер: OpenCode CLI"
            )
            config.llm_provider = "opencode_cli"
    elif getattr(config, "llama_autostart", False):
        local_server = LLAMAServer(config)

        def start_fallback() -> None:
            if local_server is not None and local_server.ensure_started():
                logger.info("Локальный резерв LLM готов: http://127.0.0.1:%d/v1",
                            config.llama_port)
            else:
                logger.warning("Локальный резерв LLM не поднялся")

        threading.Thread(target=start_fallback, name="llama-fallback", daemon=True).start()
    return local_server


async def _start_proactive(service: ApiService, config) -> None:
    ok = await asyncio.to_thread(service.assistant.proactive.start)
    service.events.publish("proactive.state", {"enabled": ok, "error": "" if ok else PUBLIC_ERROR})
    if not getattr(config, "realtime_enabled", False):
        return
    try:
        await service._toggle_realtime(True)
        service.events.publish("realtime.state", {"running": True})
    except Exception as error:  # noqa: BLE001
        report_error(error, "realtime_start_failed")
        service.events.publish("realtime.state", {"running": False, "error": PUBLIC_ERROR})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lyci 2.0 backend")
    parser.add_argument("--port", type=int, default=int(os.getenv("LYCI_PORT", "8765")))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--dev", action="store_true",
                        help="разрешить запросы с Vite dev-сервера без токена")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check-embedding", type=Path, metavar="RESULT_JSON",
                        help="проверить локальные эмбеддинги без запуска API и записать результат")
    checks.add_argument("--check-vad", type=Path, metavar="RESULT_JSON",
                        help="проверить Silero VAD на тишине без микрофона и запуска API")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    sanitize_proxy_env()

    if args.check_vad:
        import math
        import traceback

        try:
            import torch
            from silero_vad import load_silero_vad

            model = load_silero_vad(onnx=True)
            probability = float(model(torch.zeros(512), 16000).item())
            if not math.isfinite(probability) or not 0 <= probability <= 1:
                raise RuntimeError("Некорректный результат Silero VAD")
            result = {"ok": True, "speech_probability": probability}
        except Exception as error:
            result = {"ok": False, "error": str(error), "traceback": traceback.format_exc()}
        args.check_vad.parent.mkdir(parents=True, exist_ok=True)
        args.check_vad.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if result["ok"] else 1

    if args.check_embedding:
        # Exercise the same frozen imports and model loader without touching
        # the user's configuration, PostgreSQL, dialogues or memory.
        import math
        import traceback
        from assistant.config import LLMConfig
        from assistant.llm.local_embedding import LocalEmbedding

        async def check_embedding() -> dict:
            embedding = LocalEmbedding(LLMConfig(
                provider="local", model="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                dimensions=384,
            ))
            try:
                vector = await embedding.embed_one("Проверка локальной памяти.")
                norm = math.sqrt(sum(value * value for value in vector))
                if len(vector) != 384 or not all(math.isfinite(value) for value in vector) or not 0.9 < norm < 1.1:
                    raise RuntimeError("Некорректный вектор эмбеддинга")
                return {"ok": True, "dimensions": len(vector), "norm": norm}
            finally:
                await embedding.aclose()

        try:
            result = asyncio.run(check_embedding())
        except Exception as error:
            result = {"ok": False, "error": str(error), "traceback": traceback.format_exc()}
        args.check_embedding.parent.mkdir(parents=True, exist_ok=True)
        args.check_embedding.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if result["ok"] else 1

    config = load_config()
    setup_logging(config.log_file)
    logger.info("Запуск Lyci 2.0 (backend + API)")

    local_server = _bootstrap_llama(config)

    events = EventHub()
    assistant = LucyAssistant(config)
    token = os.getenv("LYCI_TOKEN", "").strip() or secrets.token_urlsafe(32)
    dev_mode = bool(args.dev or os.getenv("LYCI_DEV", "").strip() in ("1", "true", "yes"))
    service = ApiService(
        config, assistant, events, token=token, dev_mode=dev_mode,
        on_shutdown=lambda: setattr(server, "should_exit", True),
    )
    service.bind_callbacks()

    port = _free_port(args.port, args.host)
    runtime_file = _runtime_path()
    url = f"http://{args.host}:{port}"

    @asynccontextmanager
    async def lifespan(app) -> None:
        loop = asyncio.get_running_loop()
        events.bind_loop(loop)
        events.seed_history(service.history(120))
        _write_runtime_file(runtime_file, {
            "pid": os.getpid(),
            "host": args.host,
            "port": port,
            "url": url,
            "ws": f"ws://{args.host}:{port}/ws",
            "token": token,
            "version": "2.0",
            "dev_mode": dev_mode,
            "started_at": time.time(),
        })
        logger.info("API доступен: %s (dev=%s)", url, dev_mode)
        events.publish("server.ready", {
            "url": url, "assistant": "Lyci", "version": "2.0", "dev_mode": dev_mode,
        })
        startup = asyncio.create_task(_start_proactive(service, config), name="backend-startup")
        try:
            yield
        finally:
            logger.info("Остановка Lyci…")
            try:
                # Дождаться запуска bridge, чтобы shutdown не пропустил ещё
                # создающийся пул и фоновый поток.
                try:
                    await startup
                finally:
                    await service.shutdown()
            finally:
                if local_server is not None:
                    local_server.stop()
                _remove_runtime_file(runtime_file)
                logger.info("Lyci остановлена")

    app = create_app(service, ui_dist=_ui_dist(), lifespan=lifespan)

    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        app,
        host=args.host,
        port=port,
        log_config=None,
        log_level="warning",
        access_log=False,
    ))
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
