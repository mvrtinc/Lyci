"""Verify a frozen voice engine in an isolated profile, including clean shutdown.

python scripts/verify_frozen_voice.py dist/Lyci/backend/lyci-server.exe --engine silero
Use --audible to test a real output device; the default uses SDL's dummy driver.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import urllib.request

from websockets.sync.client import connect


def verify(backend: Path, engine: str, audible: bool, timeout: float, cancel: bool = False) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    diagnostics = Path(tempfile.gettempdir()) / "lyci-runtime-checks"
    diagnostics.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lyci-voice-check-") as folder:
        profile = Path(folder)
        runtime_file = profile / "runtime.json"
        (profile / "config.json").write_text(json.dumps({
            "assistant_database_url": "", "llm_provider": "gemini", "llama_autostart": False,
            "realtime_enabled": False, "tts_enabled": True, "tts_engine": engine,
            "silero_speaker": "aidar", "file_tools_enabled": False,
            "system_tools_enabled": False, "web_tools_enabled": False,
        }), encoding="utf-8")
        env = os.environ.copy()
        ports = {"silero": "8793", "xtts": "8813", "edge": "8833"}
        env.update(LYCI_DATA_DIR=folder, LYCI_RUNTIME_FILE=str(runtime_file), LYCI_PORT=ports[engine])
        env.pop("ASSISTANT_DATABASE_URL", None)
        if not audible:
            env["SDL_AUDIODRIVER"] = "dummy"
        tag = engine + ("-cancel" if cancel else "")
        with (diagnostics / f"{tag}-console.log").open("w", encoding="utf-8") as console:
            process = subprocess.Popen([str(backend)], cwd=backend.parent, env=env,
                stdin=subprocess.DEVNULL, stdout=console, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f"Backend exited with {process.returncode}")
                    try:
                        runtime = json.loads(runtime_file.read_text(encoding="utf-8"))
                        with opener.open(runtime["url"] + "/api/health", timeout=2) as response:
                            health = json.load(response)
                        if health["pid"] == process.pid and health["voice"]["tts"] == engine:
                            break
                    except (OSError, ValueError):
                        pass
                    time.sleep(0.25)
                else:
                    raise TimeoutError("Backend startup timed out")

                def request(path: str, body=None):
                    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode()
                    req = urllib.request.Request(runtime["url"] + path, data=payload,
                        method="POST", headers={"X-Lyci-Token": runtime["token"],
                                               "Content-Type": "application/json"})
                    with opener.open(req, timeout=5) as response:
                        return json.load(response)

                with connect(runtime["ws"] + "?token=" + runtime["token"], proxy=None,
                             open_timeout=5, close_timeout=2) as socket:
                    assert json.loads(socket.recv(timeout=5))["type"] == "hello"
                    voice = request("/api/voice/test", {"text": "Проверка озвучки."})
                    assert voice["ok"]
                    request_id = voice.get("request_id")
                    started = False
                    deadline = time.monotonic() + timeout
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("Voice synthesis timed out")
                        event = json.loads(socket.recv(timeout=remaining))
                        if "error" in event["type"]:
                            raise RuntimeError(f"Voice failed: {event['data']}")
                        if event.get("data", {}).get("request_id") == request_id:
                            if cancel and event["type"] == "turn.cancelled":
                                print(f"{engine}: native synthesis cancellation/drain OK", flush=True)
                                break
                            if not cancel and event["type"] == "turn.completed":
                                assert started
                                break
                            if event["type"] == "turn.failed":
                                raise RuntimeError("Voice request failed")
                        if event["type"] != "voice.state":
                            continue
                        state = event["data"]["state"]
                        if state == "speaking":
                            started = True
                            print(f"{engine}: synthesis started", flush=True)
                            if cancel:
                                assert request_id, "Cancellation requires a request ID"
                                result = request(f"/api/chat/requests/{request_id}/cancel", {})
                                assert result["state"] in ("cancelling", "cancelled")
                        elif state == "idle" and started:
                            if not cancel:
                                print(f"{engine}: synthesis and playback OK", flush=True)
                                if not request_id:
                                    break
                    assert request("/api/shutdown")["ok"]
                    assert process.wait(timeout=35) == 0
                    assert not runtime_file.exists()
                    print(f"{engine}: shutdown with connected WebSocket OK", flush=True)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=15)
                for log in (profile / "logs").glob("*.log"):
                    shutil.copy2(log, diagnostics / f"{tag}-runtime.log")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", type=Path)
    parser.add_argument("--engine", required=True, choices=("silero", "xtts", "edge"))
    parser.add_argument("--audible", action="store_true")
    parser.add_argument("--cancel", action="store_true", help="отменить запрос во время синтеза и дождаться завершения")
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args()
    executable = args.backend.resolve(strict=True)
    verify(executable, args.engine, args.audible, args.timeout, args.cancel)
