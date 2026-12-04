import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from assistant.memory.writer import MemoryWriteGateway
from assistant.ooda.orchestrator import Observation, OODAOrchestrator, OODAResult
from conftest import make_cfg, FakeLLM, FakePool


def stores():
    return SimpleNamespace(extract_from_dialog=AsyncMock(return_value=['fact']), store=AsyncMock()), SimpleNamespace(summarize_and_store=AsyncMock())


@pytest.mark.asyncio
async def test_gateway_separates_sources_and_deduplicates_only_same_user_turn():
    facts, episodes = stores()
    writer = MemoryWriteGateway(facts, episodes)
    observed = []
    first = writer.submit(1, 'user', 'answer', turn_id='request', observer=observed.append)
    assert writer.submit(1, 'different', 'answer', turn_id='request') is None
    await first
    await writer.submit(2, 'user', 'answer', turn_id='request')
    assert observed == [first]
    facts.extract_from_dialog.assert_any_await('user')
    assert facts.store.await_count == 2
    assert episodes.summarize_and_store.await_args_list[0].args == ('user: user\nassistant: answer', 1)


@pytest.mark.asyncio
async def test_fact_failure_preserves_episode_and_never_implicitly_retries():
    facts, episodes = stores()
    facts.store.side_effect = RuntimeError('offline')
    writer = MemoryWriteGateway(facts, episodes)
    result = await writer.submit(1, 'user', 'answer', turn_id='once')
    assert result == {'facts': 'failed', 'episodes': 'processed'}
    assert writer.submit(1, 'user', 'answer', turn_id='once') is None
    assert episodes.summarize_and_store.await_count == 1


@pytest.mark.asyncio
async def test_cancel_after_extraction_prevents_both_writes():
    facts, episodes = stores()
    wanted = True
    async def extract(text):
        nonlocal wanted
        wanted = False
        return ['fact']
    facts.extract_from_dialog.side_effect = extract
    writer = MemoryWriteGateway(facts, episodes)
    await writer.submit(1, 'user', 'answer', should_continue=lambda: wanted)
    facts.store.assert_not_awaited()
    episodes.summarize_and_store.assert_not_awaited()
    assert writer.submit(1, 'user', 'answer', should_continue=lambda: False) is None


@pytest.mark.asyncio
async def test_explicit_cancellation_does_not_become_store_failure_or_episode():
    facts, episodes = stores()
    facts.extract_from_dialog.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await MemoryWriteGateway(facts, episodes).submit(1, 'user', 'answer')
    episodes.summarize_and_store.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_exchange_never_starts_model_jobs():
    facts, episodes = stores()
    writer = MemoryWriteGateway(facts, episodes)
    assert writer.submit(1, 'user', '') is None
    assert writer.submit(1, '', 'answer') is None
    facts.extract_from_dialog.assert_not_awaited()


@pytest.mark.asyncio
async def test_host_defers_writes_until_commit_but_standalone_keeps_them():
    facts, episodes = stores()
    engine = OODAOrchestrator(make_cfg(), FakeLLM(), FakeLLM(), FakePool(), documents=None,
        facts=facts, episodes=episodes, goals=None, tools=None, notify=None)
    engine._run_cycle = AsyncMock(return_value=OODAResult(mode='silent', reply='answer'))
    jobs = []
    engine.memory_job_observer = jobs.append
    engine.memory_committed_by_host = True
    await engine._handle(Observation(1, 'user'))
    assert jobs == []
    engine._spawn_memory_jobs(Observation(1, 'user'), 'answer', turn_id='commit')
    await asyncio.gather(*jobs)
    assert facts.extract_from_dialog.await_count == 1
    jobs.clear()
    engine.memory_committed_by_host = False
    await engine._handle(Observation(1, 'user'))
    await asyncio.gather(*jobs)
    assert facts.extract_from_dialog.await_count == 2
