# -*- coding: utf-8 -*-
"""Тесты моста Люси ↔ proactive_assistant (регрессии без PostgreSQL)."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[2] / "proactive_assistant" / "src"),
)

from core.proactive_bridge import ProactiveBridge  # noqa: E402


def test_scheduler_starts_on_running_bridge_loop_after_hooks_are_installed(monkeypatch):
    import asyncio
    order = []

    class Scheduler:
        def start(self):
            assert asyncio.get_running_loop() is bridge.loop
            order.append('scheduler')

        def stop(self):
            pass

    class Assistant:
        scheduler = Scheduler()

        async def shutdown(self):
            order.append('shutdown')

    async def create(**kwargs):
        assert kwargs['start_scheduler'] is False
        return Assistant()

    monkeypatch.setattr('assistant.app.create_assistant', create)
    bridge = ProactiveBridge(database_dsn='test')
    monkeypatch.setattr(bridge, '_register_system_tools', lambda: order.append('hooks'))
    try:
        assert bridge.start(5)
        assert order == ['hooks', 'scheduler']
    finally:
        bridge.stop(5)
    assert order[-1] == 'shutdown'


def test_bridge_shutdown_drains_native_tool_before_cancelling_loop_tasks():
    import asyncio
    import threading
    from assistant.tools.registry import ToolRegistry

    entered, release = threading.Event(), threading.Event()
    effects = []

    class Pool:
        async def execute(self, *args):
            pass

    class Web:
        def fetch_page(self, *args, **kwargs):
            entered.set()
            assert release.wait(8)
            effects.append('finished')
            return {'ok': True}

    loop = asyncio.new_event_loop()
    registry = ToolRegistry(Pool())
    bridge = ProactiveBridge(web=Web())
    bridge._assistant = SimpleNamespace(orchestrator=SimpleNamespace(tools=registry))
    bridge._register_system_tools()
    worker = loop.create_task(registry.run(user_id=1, action_type='fetch_page', params={'url':'https://example.test'}, autonomy_level=4, risk_action_types=()))
    timer = threading.Timer(4, release.set)
    try:
        assert loop.run_until_complete(asyncio.to_thread(entered.wait, 3))
        timer.start()
        loop.run_until_complete(bridge._drain_tasks())
        assert effects == ['finished']
        assert worker.done() and not worker.cancelled()
    finally:
        release.set()
        timer.cancel()
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()


def test_stop_during_startup_closes_the_created_assistant(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import asyncio

    entered, release = threading.Event(), threading.Event()
    shutdowns = []

    class FakeAssistant:
        scheduler = SimpleNamespace(stop=lambda: None)

        async def shutdown(self):
            shutdowns.append(True)

    async def create(**kwargs):
        entered.set()
        await asyncio.to_thread(release.wait, 3)
        return FakeAssistant()

    monkeypatch.setattr("assistant.app.create_assistant", create)
    bridge = ProactiveBridge(database_dsn="test")
    monkeypatch.setattr(bridge, "_register_system_tools", lambda: None)
    with ThreadPoolExecutor(max_workers=2) as executor:
        startup = executor.submit(bridge.start, 5)
        try:
            assert entered.wait(3)
            stopping = executor.submit(bridge.stop, 5)
            assert bridge._stop_requested.wait(3)
            release.set()
            stopping.result(timeout=5)
            startup.result(timeout=5)
        finally:
            release.set()
            bridge.stop(5)
    assert shutdowns == [True]
    assert not bridge.enabled
    assert bridge._loop is None


class FakeLoop:
    """Запоминает отложенные вызовы, не запуская event loop."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def call_soon_threadsafe(self, fn, *args) -> None:
        self.calls.append((fn, args))


class FakeOrchestrator:
    def __init__(self) -> None:
        self.recorded: list[tuple] = []

    def remember(self, user_id: int, role: str, text: str) -> None:
        self.recorded.append((user_id, role, text))


def _enabled_bridge() -> tuple[ProactiveBridge, FakeLoop, FakeOrchestrator]:
    orchestrator = FakeOrchestrator()
    bridge = ProactiveBridge()
    bridge._assistant = SimpleNamespace(orchestrator=orchestrator)
    bridge._loop = FakeLoop()
    bridge._ready.set()
    return bridge, bridge._loop, orchestrator


def test_remember_schedules_sync_method() -> None:
    """`remember` синхронный — его нельзя отдавать в run_coroutine_threadsafe."""
    bridge, loop, orchestrator = _enabled_bridge()

    bridge.remember("assistant", "Привет!")

    assert len(loop.calls) == 1
    fn, args = loop.calls[0]
    assert fn == orchestrator.remember
    assert args == (1, "assistant", "Привет!")


def test_remember_ignores_empty_text_and_disabled_bridge() -> None:
    bridge, loop, _ = _enabled_bridge()
    bridge.remember("assistant", "   ")
    assert loop.calls == []

    disabled = ProactiveBridge()
    disabled.remember("assistant", "текст")
    assert disabled._loop is None


def test_remember_survives_stopped_loop() -> None:
    """После остановки loop запись в окно диалога не должна ронять Люси."""
    bridge, loop, _ = _enabled_bridge()

    def fail(*_args) -> None:
        raise RuntimeError("Event loop is closed")

    loop.call_soon_threadsafe = fail  # type: ignore[method-assign]
    bridge.remember("assistant", "ответ")  # не бросает


class FakeWeb:
    def __init__(self) -> None:
        self.searches: list[str] = []
        self.pages: list[str] = []

    def search(self, query: str, *, max_results: int = 5) -> dict:
        self.searches.append(query)
        return {"ok": True, "query": query, "results": []}

    def fetch_page(self, url: str, *, max_chars: int = 4000) -> dict:
        self.pages.append(url)
        return {"ok": True, "url": url, "text": "text"}


def test_register_web_tools_without_system_controller() -> None:
    """Веб-инструменты OODA работают и при выключенных system_tools."""
    from assistant.tools.registry import ToolRegistry

    registry = ToolRegistry(pool=None)  # type: ignore[arg-type]
    bridge = ProactiveBridge(web=FakeWeb())
    bridge._assistant = SimpleNamespace(orchestrator=SimpleNamespace(tools=registry))

    bridge._register_system_tools()

    assert registry.get("web_search") is not None
    assert registry.get("fetch_page") is not None
    assert registry.get("open_url") is None
