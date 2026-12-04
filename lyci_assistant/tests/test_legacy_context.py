import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from core.assistant import LucyAssistant


def assistant(mode='unified', answer='Ответ из PostgreSQL'):
    obj = LucyAssistant.__new__(LucyAssistant)
    obj.config = SimpleNamespace(scenarios_enabled=False)
    obj.proactive = SimpleNamespace(enabled=True, assistant_obj=SimpleNamespace(cfg=SimpleNamespace(memory_read_mode=mode)), remember=Mock())
    obj.memory = SimpleNamespace(available=True, query_context=Mock(return_value='old graph'))
    obj.rag = SimpleNamespace(build_context=Mock(return_value='legacy context'))
    obj.llm = SimpleNamespace(ask=Mock(return_value='Ответ fallback'), append_exchange=Mock())
    obj._recent_dialogue_context = Mock(return_value='recent')
    obj._ask_via_ooda = Mock(return_value=answer)
    return obj


def test_canonical_reads_do_not_decay_old_graph_or_run_old_rag():
    obj = assistant()
    assert obj.generate_reply('Расскажи о памяти') == 'Ответ из PostgreSQL'
    obj.memory.query_context.assert_not_called()
    obj.rag.build_context.assert_not_called()


def test_fallback_builds_old_context_once_only_when_needed():
    obj = assistant(answer=None)
    assert obj.generate_reply('Расскажи о памяти') == 'Ответ fallback'
    obj.memory.query_context.assert_called_once()
    obj.rag.build_context.assert_called_once()
    obj.llm.ask.assert_called_once_with('Расскажи о памяти', context='legacy context')


def test_legacy_rollback_preserves_former_read_path():
    obj = assistant(mode='legacy')
    assert obj.generate_reply('Расскажи о памяти') == 'Ответ из PostgreSQL'
    obj.memory.query_context.assert_called_once()
    obj._ask_via_ooda.assert_called_once_with('Расскажи о памяти', 'legacy context', screen_context='')

def test_bridge_shutdown_waits_for_native_archive_read_beyond_general_timeout(tmp_path):
    from core.proactive_bridge import ProactiveBridge
    from assistant.memory.legacy import LegacyMemoryAdapter
    adapter = LegacyMemoryAdapter(tmp_path / "memory", tmp_path / "rag")

    async def scenario():
        started, finished = threading.Event(), threading.Event()
        def slow_snapshot(user_id):
            started.set()
            time.sleep(3.4)
            finished.set()
            return [], {'records': 0, 'by_layer': {}, 'degraded': []}
        adapter.snapshot = slow_snapshot
        bridge = ProactiveBridge()
        bridge._assistant = SimpleNamespace(orchestrator=SimpleNamespace(legacy_memory=adapter))
        read = asyncio.create_task(adapter.retrieve('Lyci', 1))
        assert await asyncio.to_thread(started.wait, 1)
        await bridge._drain_tasks()
        assert finished.is_set(), 'Native archive worker survived bridge task cancellation'
        assert not read.cancelled()
        await read
    asyncio.run(scenario())


def test_bridge_rejects_late_tool_execution_after_stop_requested():
    from core.proactive_bridge import ProactiveBridge
    from core.requests import RequestCancelled
    bridge = ProactiveBridge()
    bridge._check_execution()
    bridge._stop_requested.set()
    with pytest.raises(RequestCancelled):
        bridge._check_execution()


@pytest.mark.parametrize('accepted', [True, False])
def test_host_commits_dialogue_and_uses_only_selected_writer(accepted):
    obj = assistant()
    obj.proactive.commit_memory = Mock(return_value=accepted)
    obj.rag.extract_and_save_facts = Mock(return_value=['legacy fact'])
    obj.llm.extract_facts = Mock()
    obj.memory.ingest = Mock()
    obj._save_dialogue = Mock()
    obj._set_pending_exchange = Mock()
    obj._commit_turn('user', 'answer')
    obj._save_dialogue.assert_called_once_with('user', 'answer')
    obj.proactive.commit_memory.assert_called_once_with('user', 'answer')
    assert obj.rag.extract_and_save_facts.call_count == (0 if accepted else 1)
    assert obj.memory.ingest.call_count == (0 if accepted else 1)


def test_uncertain_gateway_registration_never_replays_via_legacy():
    obj = assistant()
    obj.proactive.commit_memory = Mock(side_effect=RuntimeError('unknown'))
    obj._save_dialogue = Mock()
    obj.rag.extract_and_save_facts = Mock()
    with pytest.raises(RuntimeError):
        obj._commit_turn('user', 'answer')
    obj.rag.extract_and_save_facts.assert_not_called()


def test_bridge_commit_tracks_memory_until_request_worker_finishes():
    from core.proactive_bridge import ProactiveBridge
    from core.requests import RequestRuntime
    from assistant.memory.writer import MemoryWriteGateway
    from unittest.mock import AsyncMock
    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever)
    loop_thread.start()
    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    async def extract(text):
        entered.set()
        await asyncio.to_thread(release.wait, 5)
        return []
    writer = MemoryWriteGateway(SimpleNamespace(extract_from_dialog=extract),
        SimpleNamespace(summarize_and_store=AsyncMock()))
    engine = SimpleNamespace(cfg=SimpleNamespace(memory_write_mode='unified'), tools=SimpleNamespace())
    def spawn(obs, reply, *, turn_id):
        return writer.submit(obs.user_id, obs.text, reply, turn_id=turn_id,
            should_continue=engine.memory_should_continue, observer=engine.memory_job_observer)
    engine._spawn_memory_jobs = spawn
    bridge = ProactiveBridge()
    bridge._loop = loop
    bridge._assistant = SimpleNamespace(orchestrator=engine)
    bridge._ready.set()
    bridge._register_system_tools()
    runtime = RequestRuntime(threading.Lock())
    request = runtime.begin()
    outcomes = []
    def run():
        try:
            outcomes.append(runtime.execute(request, bridge.commit_memory, 'user', 'answer'))
        finally:
            completed.set()
    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert entered.wait(2)
        assert not completed.wait(.1), 'Request finished while its memory job was still active'
        assert runtime.snapshot()['state'] == 'running'
        release.set()
        worker.join(5)
        assert completed.is_set() and outcomes == [True]
        assert runtime.snapshot() is None
        assert request.state == 'completed'
    finally:
        release.set()
        worker.join(5)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(5)
        loop.close()
