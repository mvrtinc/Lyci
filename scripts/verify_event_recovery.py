"""Smoke-test a real backend's replay, restart resync and shutdown in isolation.

python scripts/verify_event_recovery.py dist/lyci-server/lyci-server.exe
No microphone, speech, LLM requests or user database are used.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from websockets.sync.client import connect


def verify(backend: Path) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory(prefix="lyci-events-check-") as folder:
        profile = Path(folder)
        runtime_path = profile / "runtime.json"
        (profile / "config.json").write_text(json.dumps({
            "assistant_database_url": "", "llm_provider": "gemini", "llama_autostart": False,
            "realtime_enabled": False, "tts_enabled": False, "file_tools_enabled": False,
            "system_tools_enabled": False, "web_tools_enabled": False,
        }), encoding="utf-8")
        env = os.environ.copy()
        env.pop("ASSISTANT_DATABASE_URL", None)
        env.pop("LYCI_TOKEN", None)
        env.update(LYCI_DATA_DIR=folder, LYCI_RUNTIME_FILE=str(runtime_path), LYCI_PORT="8853")
        diagnostics = Path(tempfile.gettempdir()) / "lyci-runtime-checks"
        diagnostics.mkdir(exist_ok=True)
        previous = None
        for run in range(2):
            with (diagnostics / f"events-{run}.log").open("w", encoding="utf-8") as log:
                command = [sys.executable, str(backend)] if backend.suffix == ".py" else [str(backend)]
                process = subprocess.Popen(command, cwd=backend.parent, env=env,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 120
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            raise RuntimeError(f"Backend exited: {process.returncode}")
                        try:
                            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
                            with opener.open(runtime["url"] + "/api/health", timeout=2) as response:
                                health = json.load(response)
                            if health["pid"] == process.pid:
                                break
                        except (OSError, ValueError):
                            pass
                        time.sleep(0.25)
                    else:
                        raise TimeoutError("Backend startup timed out")

                    def request(path: str, *, post: bool = False):
                        req = urllib.request.Request(runtime["url"] + path,
                            data=b"{}" if post else None,
                            headers={"X-Lyci-Token": runtime["token"], "Content-Type": "application/json"})
                        with opener.open(req, timeout=10) as response:
                            return json.load(response)

                    try:
                        request("/api/memory/profile")
                        raise AssertionError("Isolated profile must not have a database")
                    except urllib.error.HTTPError as error:
                        assert error.code == 503
                        assert json.load(error)["code"] == "backend_not_ready"

                    snapshot = request("/api/state")
                    if previous is None:
                        # Publish while disconnected, then replay from the snapshot.
                        for _ in range(3):
                            assert request("/api/chat/new", post=True)["ok"]
                        published_cursor = request("/api/state")["cursor"]
                        cursor = snapshot
                    else:
                        assert runtime["token"] != previous["token"]
                        assert snapshot["session_id"] != previous["session_id"]
                        cursor = previous
                    query = urllib.parse.urlencode({
                        "token": runtime["token"], "after": cursor["cursor"],
                        "session_id": cursor["session_id"],
                    })
                    with connect(runtime["ws"] + "?" + query, proxy=None,
                                 open_timeout=5, close_timeout=2) as socket:
                        assert json.loads(socket.recv(timeout=5))["type"] == "hello"
                        if previous is None:
                            replay = [json.loads(socket.recv(timeout=5))
                                      for _ in range(published_cursor - cursor["cursor"])]
                            assert sum(item["type"] == "chat.cleared" for item in replay) == 3
                            assert [item["seq"] for item in replay] == list(range(cursor["cursor"] + 1,
                                                                                   published_cursor + 1))
                            assert all(item["session_id"] == snapshot["session_id"] for item in replay)
                            previous = {**snapshot, "token": runtime["token"]}
                        else:
                            assert json.loads(socket.recv(timeout=5))["type"] == "resync.required"
                        assert request("/api/shutdown", post=True)["ok"]
                        assert process.wait(timeout=30) == 0
                    assert not runtime_path.exists(), "Shutdown must remove its runtime file"
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=10)
        print("PASS: replay, startup 503, restart resync/token rotation and clean shutdown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", type=Path)
    arguments = parser.parse_args()
    verify(arguments.backend.resolve(strict=True))
