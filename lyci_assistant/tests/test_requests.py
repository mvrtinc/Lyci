"""Request ownership must outlive HTTP waits and cancelled blocking workers."""
import asyncio
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from api.events import EventHub
from api.service import ApiService
from config import AppConfig
from core.assistant import LucyAssistant
from core.file_tools import FileManager
from core.requests import RequestAlreadySeen, RequestBusy, RequestRuntime, check_cancelled
from realtime.context_manager import ContextManager
from realtime.pipeline import ReplyPipeline


def assistant_fixture(generate):
    assistant = LucyAssistant.__new__(LucyAssistant)
    assistant.window = None
    assistant._process_lock = threading.Lock()
    assistant.requests = RequestRuntime(assistant._process_lock)
    assistant._lip_sync = SimpleNamespace(reset=lambda: None, process_volume=lambda value: None)
    spoken, committed = [], []
    assistant.tts = SimpleNamespace(stop=lambda: None,
        speak=lambda text, **kwargs: spoken.append(text))
    assistant._finalize_pending_with_default = lambda: None
    assistant.generate_reply = generate
    assistant._commit_turn = lambda *args: committed.append(args)
    assistant.on_status = assistant.on_user_message = assistant.on_assistant_message = assistant.on_error = None
    return assistant, spoken, committed


def service_fixture(generate):
    assistant, spoken, committed = assistant_fixture(generate)
    events = EventHub()
    events.bind_loop(asyncio.get_running_loop())
    service = ApiService(AppConfig(), assistant, events)
    assistant.on_status = service.on_status
    assistant.on_user_message = service.on_user_message
    assistant.on_assistant_message = service.on_assistant_message
    return service, assistant, events, spoken, committed


@pytest.mark.asyncio
async def test_cancelled_generation_holds_ownership_and_drops_late_reply():
    entered, release = threading.Event(), threading.Event()

    def generate(text):
        entered.set()
        assert release.wait(3)
        return "late answer"

    service, assistant, events, spoken, committed = service_fixture(generate)
    identifier = str(uuid4())
    task = asyncio.create_task(service.run_turn("first", request_id=identifier))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert service.cancel_turn(identifier)["state"] == "cancelling"
        assert service.cancel_turn(identifier)["state"] == "cancelling"
        with pytest.raises(Exception) as error:
            await service.run_turn("second")
        assert error.value.status_code == 409
        await asyncio.sleep(0)
        snapshot = events.snapshot()
        assert snapshot["busy"] and snapshot["active_request"]["state"] == "cancelling"
        release.set()
        result = await task
        assert result["state"] == "cancelled" and result["reply"] == ""
        await asyncio.sleep(0)
        assert not events.snapshot()["busy"]
        assert events.snapshot()["active_request"] is None
        assert not spoken and not committed
        assert [item["role"] for item in events.snapshot()["messages"]] == ["user"]
        kinds = [event["type"] for event in events._journal]
        assert kinds.count("turn.started") == kinds.count("turn.cancelled") == 1
        assert kinds.count("turn.cancelling") == 1
        assert "turn.completed" not in kinds
        assistant.generate_reply = lambda text: "fresh answer"
        assert (await service.run_turn("third"))["state"] == "completed"
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_lost_http_wait_does_not_release_worker_or_start_a_second_request():
    entered, release = threading.Event(), threading.Event()

    def process(text):
        entered.set()
        assert release.wait(3)
        return "answer"

    service, _, _, _, _ = service_fixture(process)
    identifier = str(uuid4())
    task = asyncio.create_task(service.run_turn("first", request_id=identifier))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert service.request_state(identifier)["state"] == "running"
        with pytest.raises(Exception) as error:
            await service.run_turn("second")
        assert error.value.status_code == 409
    finally:
        release.set()
        await asyncio.gather(*service._turn_tasks)
    assert service.request_state(identifier)["state"] == "completed"


@pytest.mark.asyncio
async def test_cancel_before_admission_and_reused_id_never_execute():
    calls = []
    service, _, _, _, _ = service_fixture(lambda text: calls.append(text) or "answer")
    identifier = str(uuid4())
    assert service.cancel_turn(identifier)["state"] == "cancelled"
    with pytest.raises(Exception) as error:
        await service.run_turn("cancelled before arrival", request_id=identifier)
    assert error.value.status_code == 409
    assert not calls
    fresh = str(uuid4())
    assert (await service.run_turn("accepted once", request_id=fresh))["state"] == "completed"
    with pytest.raises(Exception) as error:
        await service.run_turn("same ID", request_id=fresh)
    assert error.value.status_code == 409
    assert calls == ["accepted once"]


@pytest.mark.asyncio
async def test_cancel_unblocks_confirmation_without_writing_file(tmp_path, caplog):
    service, assistant, events, spoken, committed = service_fixture(None)
    files = FileManager(tmp_path, confirm_callback=service.confirm)
    assistant.generate_reply = lambda text: str(files.create_file("never.txt", "content"))
    identifier = str(uuid4())
    task = asyncio.create_task(service.run_turn("create", request_id=identifier))
    for _ in range(200):
        if events.snapshot()["confirms"]:
            break
        await asyncio.sleep(0.005)
    assert events.snapshot()["confirms"]
    service.cancel_turn(identifier)
    result = await asyncio.wait_for(task, 2)
    assert result["state"] == "cancelled"
    assert not (tmp_path / "never.txt").exists()
    assert not spoken and not committed
    await asyncio.sleep(0)
    assert not events.snapshot()["confirms"]
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


def test_runtime_context_blocks_new_tools_and_is_restored_after_completion():
    runtime = RequestRuntime()
    request = runtime.begin()

    def cancelled_action():
        runtime.cancel(request.request_id)
        check_cancelled()

    from core.requests import RequestCancelled, current_request
    with pytest.raises(RequestCancelled):
        runtime.execute(request, cancelled_action)
    assert current_request() is None
    assert runtime.snapshot() is None
    with pytest.raises(RequestAlreadySeen):
        runtime.begin(request_id=request.request_id)
    second = runtime.begin()
    assert runtime.execute(second, lambda: "ok") == "ok"


def test_dialogue_reset_cannot_race_request_admission():
    runtime = RequestRuntime()
    with runtime.exclusive():
        with pytest.raises(RequestBusy):
            runtime.begin()
    request = runtime.begin()
    with pytest.raises(RequestBusy):
        with runtime.exclusive():
            pytest.fail("Active request must own the dialogue")
    runtime.execute(request, lambda: "answer")


@pytest.mark.asyncio
async def test_stale_terminal_and_ready_status_cannot_clear_another_active_request():
    events = EventHub()
    events.bind_loop(asyncio.get_running_loop())
    events.publish("turn.started", {"request_id": "current", "state": "running"})
    events.publish("chat.status", {"text": "Готов"})
    events.publish("turn.cancelled", {"request_id": "old", "state": "cancelled"})
    await asyncio.sleep(0)
    assert events.snapshot()["busy"]
    events.publish("turn.cancelling", {"request_id": "current", "state": "cancelling"})
    events.publish("chat.status", {"text": "Готов"})
    await asyncio.sleep(0)
    assert events.snapshot()["status"] == "Отменяю…"


@pytest.mark.asyncio
async def test_snapshot_drops_cancelled_reply_and_stale_voice_events():
    events = EventHub()
    events.bind_loop(asyncio.get_running_loop())
    events.publish("turn.started", {"request_id": "first", "state": "running"})
    events.publish("turn.cancelling", {"request_id": "first", "state": "cancelling"})
    events.publish("chat.assistant", {"request_id": "first", "text": "late reply"})
    await asyncio.sleep(0)
    assert events.snapshot()["messages"] == []
    events.publish("turn.cancelled", {"request_id": "first", "state": "cancelled"})
    events.publish("turn.started", {"request_id": "second", "state": "running"})
    events.publish("chat.status", {"request_id": "second", "text": "Думаю..."})
    events.publish("voice.state", {"request_id": "first", "state": "idle"})
    events.publish("chat.status", {"text": "Готов"})
    await asyncio.sleep(0)
    snapshot = events.snapshot()
    assert snapshot["busy"] and snapshot["active_request"]["request_id"] == "second"
    assert snapshot["status"] == "Думаю..." and snapshot["voice"] == "thinking"


@pytest.mark.asyncio
async def test_realtime_cancel_drains_generation_and_shares_ownership():
    entered, release = threading.Event(), threading.Event()

    def generate(text, **kwargs):
        entered.set()
        assert release.wait(3)
        return "late voice reply"

    assistant, _, committed = assistant_fixture(generate)
    assistant._try_handle_rating_command = lambda text: False
    assistant._error_reply = str
    texts = []
    ctx = ContextManager()
    pipeline = ReplyPipeline(ctx, assistant, on_text=texts.append)
    task = asyncio.create_task(pipeline._reply("voice", ctx.bump_epoch()))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        pipeline.cancel()
        with pytest.raises(RequestBusy):
            assistant.requests.begin()
        release.set()
        await task
        assert assistant.requests.snapshot() is None
        assert not texts and not committed
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_cancelled_native_tts_synthesis_is_drained_without_late_playback(tmp_path):
    from core.tts_engine import TTSEngine

    engine = TTSEngine(AppConfig(tts_enabled=True))
    entered, release = asyncio.Event(), asyncio.Event()
    played = []
    output = tmp_path / "synth.wav"

    async def synth(text):
        entered.set()
        await release.wait()
        output.write_bytes(b"generated audio")
        return str(output)

    engine._synthesize_chunk = synth
    engine._play_with_lipsync = lambda *args: played.append(args)
    task = asyncio.create_task(engine.speak_async("test"))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done(), "ownership must outlive unfinished native synthesis"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not played and not output.exists()


@pytest.mark.asyncio
async def test_cancelled_prefetch_is_drained_and_temp_audio_removed(tmp_path, monkeypatch):
    from core.tts_engine import TTSEngine
    import core.tts_engine as module

    engine = TTSEngine(AppConfig(tts_enabled=True))
    monkeypatch.setattr(module, "split_for_tts", lambda *args, **kwargs: ["first", "prefetched"])
    entered, release = asyncio.Event(), asyncio.Event()

    async def synth(text):
        if text == "prefetched":
            entered.set()
            await release.wait()
        output = tmp_path / f"{text}.wav"
        output.write_bytes(b"audio")
        return str(output)

    engine._synthesize_chunk = synth
    engine._play_with_lipsync = lambda *args: engine.stop()
    task = asyncio.create_task(engine.speak_async("two chunks"))
    await entered.wait()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    await task
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_ooda_guard_rechecks_cancellation_after_awaiting_audit():
    from assistant.tools.registry import ToolRegistry, ToolSpec
    from core.requests import RequestCancelled, request_context

    runtime = RequestRuntime()
    request = runtime.begin()
    calls = []

    async def audit(*args):
        runtime.cancel(request.request_id)

    async def tool(params):
        calls.append(params)

    tools = ToolRegistry(SimpleNamespace(execute=audit))
    tools.before_execute = check_cancelled
    tools.register(ToolSpec("answer", "test", fn=tool))
    with request_context(request), pytest.raises(RequestCancelled):
        await tools.run(user_id=1, action_type="answer", params={},
                        autonomy_level=4, risk_action_types=())
    runtime.finish(request, "cancelled")
    assert not calls


@pytest.mark.asyncio
async def test_manual_microphone_remains_owned_after_http_disconnect_and_cancel():
    entered, release = threading.Event(), threading.Event()

    def listen():
        entered.set()
        assert release.wait(3)
        return "recognition that arrived after cancellation"

    service, assistant, events, spoken, committed = service_fixture(None)
    assistant.config = AppConfig()
    assistant.stt = SimpleNamespace(listen=listen)
    task = asyncio.create_task(service.listen_once())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        identifier = service.requests.snapshot()["request_id"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert service._voice_lock.locked()
        service.cancel_turn(identifier)
        with pytest.raises(Exception) as error:
            await service._toggle_realtime(True)
        assert error.value.status_code == 409
    finally:
        release.set()
        await asyncio.gather(*service._turn_tasks)
    assert not service._voice_lock.locked()
    assert service.request_state(identifier)["state"] == "cancelled"
    await asyncio.sleep(0)
    assert not events.snapshot()["messages"]
    assert events.snapshot()["voice"] == "idle"
    assert not spoken and not committed


@pytest.mark.asyncio
async def test_manual_microphone_completion_preserves_voice_state_contract():
    service, assistant, events, _, _ = service_fixture(None)
    assistant.stt = SimpleNamespace(listen=lambda: None)
    result = await service.listen_once()
    assert result["state"] == "completed"
    await asyncio.sleep(0)
    assert events.snapshot()["voice"] == "idle"


@pytest.mark.asyncio
async def test_sdk_error_arriving_after_cancel_is_not_reported_as_internal_failure(caplog):
    entered, release = threading.Event(), threading.Event()

    def generate(text):
        entered.set()
        assert release.wait(3)
        raise RuntimeError("late SDK error")

    service, _, _, _, _ = service_fixture(generate)
    identifier = str(uuid4())
    task = asyncio.create_task(service.run_turn("test", request_id=identifier))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        service.cancel_turn(identifier)
    finally:
        release.set()
    assert (await task)["state"] == "cancelled"
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


@pytest.mark.asyncio
async def test_request_waits_for_owned_background_memory_job():
    from concurrent.futures import Future
    from core.requests import RequestCancelled

    runtime = RequestRuntime()
    request = runtime.begin()
    tracked = threading.Event()
    background = Future()

    def process():
        request.track(background)
        tracked.set()
        return "answer"

    task = asyncio.create_task(asyncio.to_thread(runtime.execute, request, process))
    try:
        assert await asyncio.to_thread(tracked.wait, 2)
        runtime.cancel(request.request_id)
        with pytest.raises(RequestBusy):
            runtime.begin()
    finally:
        background.set_result(None)
    with pytest.raises(RequestCancelled):
        await task
    assert runtime.snapshot() is None


@pytest.mark.asyncio
async def test_request_http_routes_require_token_and_validate_ids():
    from api.app import create_app
    from httpx import ASGITransport, AsyncClient

    service, _, _, _, _ = service_fixture(lambda text: "answer")
    service.token = "test-token"
    identifier = str(uuid4())
    async with AsyncClient(transport=ASGITransport(app=create_app(service)), base_url="http://test") as client:
        path = f"/api/chat/requests/{identifier}"
        assert (await client.post(path + "/cancel")).status_code == 401
        headers = {"X-Lyci-Token": "test-token"}
        assert (await client.get(path, headers=headers)).status_code == 404
        assert (await client.post("/api/chat/requests/invalid/cancel", headers=headers)).status_code == 422
        response = await client.post(path + "/cancel", headers=headers)
        assert response.status_code == 200 and response.json()["state"] == "cancelled"
        assert (await client.get(path, headers=headers)).json()["request_id"] == identifier
        assert (await client.post("/api/chat/turn", headers=headers,
                                 json={"text": "test", "request_id": identifier})).status_code == 409
        assert (await client.post("/api/mic/listen", headers=headers,
                                 json={"request_id": identifier})).status_code == 409
        assert not service._voice_lock.locked()


def test_ooda_timeout_keeps_ownership_until_the_other_loop_has_drained():
    from concurrent.futures import ThreadPoolExecutor
    from core.proactive_bridge import ProactiveBridge
    from core.requests import RequestCancelled
    from assistant.tools.registry import ToolRegistry, ToolSpec

    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever)
    loop_thread.start()
    entered, release = threading.Event(), threading.Event()
    calls = []

    async def tool(params):
        calls.append(params)

    tools = ToolRegistry(None)
    tools.before_execute = check_cancelled
    tools.register(ToolSpec("answer", "test", fn=tool))

    async def handle(*args, **kwargs):
        entered.set()
        await asyncio.to_thread(release.wait, 3)
        return await tools.run(user_id=1, action_type="answer", params={},
                               autonomy_level=4, risk_action_types=())

    bridge = ProactiveBridge()
    bridge._assistant = SimpleNamespace(handle=handle)
    bridge._loop = loop
    bridge._ready.set()
    runtime = RequestRuntime()
    request = runtime.begin()
    try:
        with ThreadPoolExecutor() as executor:
            future = executor.submit(runtime.execute, request, lambda: bridge.handle("test", timeout=0.01))
            try:
                assert entered.wait(2)
                for _ in range(200):
                    if runtime.snapshot()["state"] == "cancelling":
                        break
                    request.cancelled.wait(0.005)
                assert runtime.snapshot()["cancel_reason"] == "timeout"
                assert not future.done()
                with pytest.raises(RequestBusy):
                    runtime.begin()
            finally:
                release.set()
            with pytest.raises(RequestCancelled):
                future.result(timeout=3)
        assert not calls
        assert runtime.snapshot(request.request_id)["state"] == "cancelled"
    finally:
        release.set()
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=3)
        loop.close()
