"""Verify real HTTP cancellation against a controlled local model, without hardware.

python scripts/verify_request_cancellation.py dist/lyci-server/lyci-server.exe
Also accepts lyci_assistant/server.py. Uses an isolated temporary profile.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from uuid import uuid4


def verify(backend: Path) -> None:
    entered, release = threading.Event(), threading.Event()
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            entered.set()
            if not release.wait(90):
                self.send_error(504)
                return
            payload = json.dumps({
                "id": "local-check", "object": "chat.completion", "created": 0,
                "model": "local-check", "choices": [{"index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Контрольный ответ."}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }, ensure_ascii=False).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The crash-recovery check deliberately kills its client.

        def log_message(self, *args):
            pass

    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    model.daemon_threads = True
    thread = threading.Thread(target=model.serve_forever, daemon=True)
    thread.start()
    diagnostics = Path(tempfile.gettempdir()) / "lyci-runtime-checks"
    diagnostics.mkdir(exist_ok=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with tempfile.TemporaryDirectory(prefix="lyci-cancellation-check-") as folder:
            profile = Path(folder)
            runtime_path = profile / "runtime.json"
            (profile / "config.json").write_text(json.dumps({
                "assistant_database_url": "", "llm_provider": "qwen",
                "qwen_base_url": f"http://127.0.0.1:{model.server_port}/v1",
                "qwen_api_key": "isolated-local-check", "model": "local-check",
                "fallback_enabled": False, "llama_autostart": False,
                "realtime_enabled": False, "tts_enabled": False,
                "file_tools_enabled": False, "system_tools_enabled": False,
                "web_tools_enabled": False, "scenarios_enabled": False,
            }), encoding="utf-8")
            env = {key: value for key, value in os.environ.items() if key not in {
                "ASSISTANT_DATABASE_URL", "LYCI_TOKEN", "QWEN_API_KEY", "QWEN_BASE_URL",
                "OPENAI_COMPAT_API_KEY", "OPENAI_COMPAT_BASE_URL", "GIGACHAT_API_KEY",
            }}
            env.update(LYCI_DATA_DIR=folder, LYCI_RUNTIME_FILE=str(runtime_path), LYCI_PORT="8873")
            command = [sys.executable, str(backend)] if backend.suffix == ".py" else [str(backend)]
            with (diagnostics / "requests-console.log").open("w", encoding="utf-8") as log:
                processes = []

                def start_backend():
                    process = subprocess.Popen(command, cwd=backend.parent, env=env,
                        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                    processes.append(process)
                    deadline = time.monotonic() + 120
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            raise RuntimeError(f"Backend exited: {process.returncode}")
                        try:
                            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
                            with opener.open(runtime["url"] + "/api/health", timeout=2) as response:
                                if json.load(response)["pid"] == process.pid and runtime.get('pid') == process.pid:
                                    return process, runtime
                        except (OSError, ValueError):
                            pass
                        time.sleep(0.25)
                    else:
                        raise TimeoutError("Backend startup timed out")

                try:
                    process, runtime = start_backend()
                    def request(path, body=None):
                        req = urllib.request.Request(runtime["url"] + path,
                            data=None if body is None else json.dumps(body).encode(),
                            headers={"X-Lyci-Token": runtime["token"], "Content-Type": "application/json"})
                        with opener.open(req, timeout=120) as response:
                            return json.load(response)

                    def rejected(path, body):
                        try:
                            request(path, body)
                        except urllib.error.HTTPError as error:
                            assert error.code == 409
                        else:
                            raise AssertionError("A second/reused request must be rejected")

                    identifier = str(uuid4())
                    with ThreadPoolExecutor() as executor:
                        future = executor.submit(request, "/api/chat/turn",
                            {"text": "Контрольный запрос.", "request_id": identifier})
                        try:
                            assert entered.wait(60), "Local model did not receive the request"
                            state = request(f"/api/chat/requests/{identifier}")
                            assert state["state"] == "running"
                            for _ in range(2):
                                assert request(f"/api/chat/requests/{identifier}/cancel", {})["state"] == "cancelling"
                            snapshot = request("/api/state")
                            assert snapshot["busy"] and snapshot["active_request"]["request_id"] == identifier
                            rejected("/api/chat/turn", {"text": "Must not start", "request_id": str(uuid4())})
                            assert len(calls) == 1
                        finally:
                            release.set()
                        result = future.result(timeout=30)
                    assert result["state"] == "cancelled" and result["reply"] == ""
                    snapshot = request("/api/state")
                    assert not snapshot["busy"] and snapshot["active_request"] is None
                    assert not any(item["role"] == "assistant" for item in snapshot["messages"])
                    rejected("/api/chat/turn", {"text": "Must not repeat", "request_id": identifier})
                    early = str(uuid4())
                    assert request(f"/api/chat/requests/{early}/cancel", {})["state"] == "cancelled"
                    rejected("/api/chat/turn", {"text": "Too late", "request_id": early})
                    fresh = request("/api/chat/turn", {"text": "Новый запрос.", "request_id": str(uuid4())})
                    assert fresh["state"] == "completed" and fresh["reply"]
                    assert request("/api/shutdown", {})["ok"]
                    assert process.wait(timeout=30) == 0
                    assert not runtime_path.exists()
                    process, runtime = start_backend()
                    before = len(calls)
                    for identifier_to_check, expected in ((identifier, 'cancelled'), (early, 'cancelled'), (fresh['request_id'], 'completed')):
                        assert request(f'/api/chat/requests/{identifier_to_check}')['state'] == expected
                        rejected('/api/chat/turn', {'text': 'No replay after restart', 'request_id': identifier_to_check})
                    assert len(calls) == before
                    entered.clear()
                    release.clear()
                    crashed = str(uuid4())
                    with ThreadPoolExecutor() as executor:
                        future = executor.submit(request, '/api/chat/turn', {'text': 'Crash check', 'request_id': crashed})
                        try:
                            assert entered.wait(60)
                            process.kill()
                            process.wait(timeout=15)
                            try:
                                future.result(timeout=15)
                            except OSError:
                                pass
                            else:
                                raise AssertionError('Killed backend must not return a successful response')
                        finally:
                            release.set()
                    before = len(calls)
                    process, runtime = start_backend()
                    recovered = request(f'/api/chat/requests/{crashed}')
                    assert recovered['state'] == 'interrupted' and recovered['recovery_reason'] == 'process_restart'
                    rejected('/api/chat/turn', {'text': 'Must not repeat interrupted request', 'request_id': crashed})
                    assert len(calls) == before
                    assert not request('/api/state')['busy']
                    assert request('/api/chat/turn', {'text': 'Fresh after crash', 'request_id': str(uuid4())})['state'] == 'completed'
                    assert request('/api/shutdown', {})['ok']
                    assert process.wait(timeout=30) == 0
                    assert not runtime_path.exists()
                    print("PASS: cancellation/drain, durable IDs, early stop, graceful restart, crash recovery without replay and shutdown")
                finally:
                    release.set()
                    for process in processes:
                        if process.poll() is None:
                            process.terminate()
                            process.wait(timeout=15)
                    for path in (profile / "logs").glob("*.log"):
                        shutil.copy2(path, diagnostics / "requests-runtime.log")
    finally:
        release.set()
        model.shutdown()
        model.server_close()
        thread.join(timeout=3)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    verify(Path(sys.argv[1]).resolve(strict=True))
