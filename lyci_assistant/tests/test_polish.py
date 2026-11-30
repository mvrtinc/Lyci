"""Проверки запуска, переносимости профиля и сборки без личных данных."""
import asyncio
import json
import os
import socket
import threading
import sys
from types import SimpleNamespace

import pytest

import build_exe
import server
from api.service import ApiService
from config import AppConfig
from core.paths import migrate_legacy_profile, profile_dir
from core.stt_engine import STTEngine
from memory_system.storage.json_file import write_json


def test_windowed_python_has_usable_standard_streams(monkeypatch):
    streams = SimpleNamespace(stdin=None, stdout=None, stderr=None)
    monkeypatch.setattr(server, "sys", streams)
    server._ensure_standard_streams()
    try:
        assert streams.stdin.read() == ""
        for name in ("stdout", "stderr"):
            stream = getattr(streams, name)
            assert isinstance(stream.isatty(), bool)
            assert stream.write("Проверка") == len("Проверка")
            stream.flush()
            assert getattr(streams, f"__{name}__") is stream
    finally:
        for name in ("stdin", "stdout", "stderr"):
            getattr(streams, name).close()


def test_existing_standard_streams_are_preserved(monkeypatch):
    from io import StringIO

    streams = SimpleNamespace(stdin=StringIO(), stdout=StringIO(), stderr=StringIO())
    original = vars(streams).copy()
    monkeypatch.setattr(server, "sys", streams)
    server._ensure_standard_streams()
    assert vars(streams) == original


def test_runtime_cleanup_does_not_delete_another_process_file(tmp_path):
    path = tmp_path / "runtime.json"
    server._write_runtime_file(path, {"pid": os.getpid() + 1, "token": "private"})
    server._remove_runtime_file(path)
    assert path.exists()
    server._write_runtime_file(path, {"pid": os.getpid()})
    server._remove_runtime_file(path)
    assert not path.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_port_selection_skips_a_real_listener():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        if port == 65535:
            pytest.skip("Нет следующего порта")
        assert server._free_port(port) > port


def test_profile_migration_preserves_original_and_existing_data(tmp_path):
    legacy, target = tmp_path / "legacy", tmp_path / "profile"
    (legacy / "databases").mkdir(parents=True)
    (legacy / "databases/fact.json").write_text('{"fact":"saved"}', encoding="utf-8")
    (legacy / "config.json").write_text(json.dumps({"api_key": "dpapi:encrypted", "base_dir": "old"}))
    migrate_legacy_profile(legacy, target)
    assert json.loads((target / "config.json").read_text())["api_key"] == "dpapi:encrypted"
    assert "base_dir" not in json.loads((target / "config.json").read_text())
    assert (legacy / "databases/fact.json").exists()
    (target / "databases/fact.json").write_text("new")
    migrate_legacy_profile(legacy, target)
    assert (target / "databases/fact.json").read_text() == "new"


def test_profile_override_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("LYCI_DATA_DIR", str(tmp_path / "isolated"))
    assert profile_dir(tmp_path / "resources") == tmp_path / "isolated"


def test_stt_startup_does_not_require_a_microphone(monkeypatch):
    def unavailable():
        raise OSError("No microphone")

    monkeypatch.setattr("speech_recognition.Microphone", unavailable)
    engine = STTEngine(AppConfig(timeout=15))
    assert engine._recognizer.operation_timeout == 15
    with pytest.raises(OSError, match="No microphone"):
        engine.listen()


@pytest.mark.asyncio
async def test_manual_listen_cannot_take_realtime_microphone():
    service = ApiService(AppConfig(), None, SimpleNamespace(publish=lambda *args: None),
                         realtime=SimpleNamespace(running=True))
    with pytest.raises(Exception) as error:
        await service.listen_once()
    assert error.value.status_code == 409
    assert not service._voice_lock.locked()


def test_failed_json_write_preserves_previous_data(tmp_path):
    path = tmp_path / "memory.json"
    write_json(path, {"saved": True})
    with pytest.raises(TypeError):
        write_json(path, {"bad": object()})
    assert json.loads(path.read_text()) == {"saved": True}
    assert list(tmp_path.iterdir()) == [path]


def test_same_size_files_are_not_considered_identical(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "a").write_text("new")
    (target / "a").write_text("old")
    build_exe.sync_dir(source, target)
    assert (target / "a").read_text() == "new"
    original_time = (source / "a").stat()
    (source / "a").write_text("two")
    os.utime(source / "a", ns=(original_time.st_atime_ns, original_time.st_mtime_ns))
    build_exe.sync_dir(source, target)
    assert (target / "a").read_text() == "two"


def test_runtime_resources_include_importable_vad_models():
    from pathlib import Path

    datas, _ = build_exe.extra_runtime_files()
    resources = {(Path(destination).as_posix(), Path(source).name) for source, destination in datas}
    for name in ("__init__.py", "silero_vad.onnx", "silero_vad_16k_op15.onnx"):
        assert ("silero_vad/data", name) in resources


def test_prepare_excludes_user_data_and_secrets(tmp_path, monkeypatch):
    backend = tmp_path / "ui/src-tauri/resources/backend"
    (backend / "databases").mkdir(parents=True)
    (backend / "databases/private.json").write_text("personal")
    (tmp_path / "lyci_assistant/databases").mkdir(parents=True)
    original = tmp_path / "lyci_assistant/databases/private.json"
    original.write_text("keep me")
    settings = tmp_path / "proactive_assistant/config/settings.yaml"
    settings.parent.mkdir(parents=True)
    settings.write_text('database:\n  dsn: "secret-value"\n')
    monkeypatch.setattr(build_exe, "ROOT", tmp_path)
    monkeypatch.setattr(build_exe, "BACKEND_RES", backend)
    voice_resources = tmp_path / "ui/src-tauri/resources/voices"
    voice_resources.mkdir(parents=True)
    (voice_resources / "previous.wav").write_bytes(b"private cached recording")
    (tmp_path / "voices").mkdir()
    (tmp_path / "voices/private.wav").write_bytes(b"keep private recording")
    monkeypatch.setattr(build_exe, "VOICES_RES", voice_resources)
    build_exe.prepare()
    assert json.loads((backend / "config.json").read_text()) == {"tts_engine": "edge"}
    assert "secret-value" not in (backend / "config/settings.yaml").read_text()
    assert not (backend / "databases").exists()
    assert original.read_text() == "keep me"
    assert list(voice_resources.iterdir()) == []
    assert (tmp_path / "voices/private.wav").read_bytes() == b"keep private recording"
    with pytest.raises(ValueError):
        build_exe.remove_generated(original.parent)


def test_public_bundle_rejects_cached_voice_recordings(tmp_path, monkeypatch):
    monkeypatch.setattr(build_exe, "VOICES_RES", tmp_path)
    build_exe.verify_public_voices()
    (tmp_path / "reference.wav").write_bytes(b"personal recording")
    with pytest.raises(RuntimeError, match="--prepare"):
        build_exe.verify_public_voices()


@pytest.mark.asyncio
async def test_realtime_toggle_does_not_block_event_loop(monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    class FakeRealtime:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            calls.append("start")
            started.set()
            return release.wait(3)

        def stop(self):
            calls.append("stop")

    monkeypatch.setitem(sys.modules, "realtime.service", SimpleNamespace(RealtimeService=FakeRealtime))
    service = ApiService(AppConfig(), None, None)
    enabling = asyncio.create_task(service._toggle_realtime(True))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        disabling = asyncio.create_task(service._toggle_realtime(False))
        await asyncio.sleep(0.01)
        assert not disabling.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(enabling, disabling), timeout=3)
        assert service.realtime is None
        assert calls == ["start", "stop"]
    finally:
        release.set()
        await enabling
