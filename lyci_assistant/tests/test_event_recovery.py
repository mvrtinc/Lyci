"""Recover missed events without hiding gaps or mixing backend lifetimes."""
import asyncio
import time

import pytest

from api.events import EventHub


def hub(**kwargs):
    events = EventHub(**kwargs)
    events.bind_loop(asyncio.get_running_loop())
    return events


async def flush():
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_snapshot_cursor_replays_events_published_before_subscribing():
    events = hub()
    events.seed_history([{"role": "user", "text": "before restart"}])
    events.publish("turn.started")
    await flush()
    snapshot = events.snapshot()
    assert snapshot["busy"]
    assert snapshot["cursor"] == 1
    events.publish("chat.assistant", {"text": "missed reply"})
    events.publish("turn.completed", {"reply": "missed reply"})
    await flush()
    stream = events.subscribe(after=snapshot["cursor"], session_id=snapshot["session_id"])
    try:
        assert (await anext(stream))["seq"] == 2
        assert (await anext(stream))["seq"] == 3
        events.publish("voice.state", {"state": "idle"})
        assert (await asyncio.wait_for(anext(stream), 1))["seq"] == 4
        state = events.snapshot()
        assert not state["busy"]
        assert [item["text"] for item in state["messages"]] == ["before restart", "missed reply"]
    finally:
        await stream.aclose()
    assert events.subscribers == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor,session", [(0, "same"), (4, "same"), (3, "old")])
async def test_expired_future_or_previous_process_cursor_requires_snapshot(cursor, session):
    events = hub(history_size=2)
    for _ in range(3):
        events.publish("test")
    await flush()
    stream = events.subscribe(after=cursor, session_id=events.session_id if session == "same" else session)
    assert (await anext(stream))["type"] == "resync.required"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert events.subscribers == 0


@pytest.mark.asyncio
async def test_slow_consumer_gets_explicit_resync_instead_of_silent_event_loss():
    events = hub(queue_size=1)
    events.publish("first")
    await flush()
    stream = events.subscribe(after=0, session_id=events.session_id)
    assert (await anext(stream))["type"] == "first"
    events.publish("missed")
    events.publish("overflow")
    events.publish("later")
    await flush()
    assert (await anext(stream))["type"] == "resync.required"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert events.subscribers == 0
    assert events.snapshot()["cursor"] == 4


@pytest.mark.asyncio
async def test_thread_payload_is_copied_and_snapshots_cannot_change_authority():
    events = hub()
    payload = {"text": "original"}
    await asyncio.to_thread(events.publish, "chat.user", payload)
    payload["text"] = "mutated"
    await flush()
    first = events.snapshot()
    first["messages"][0]["text"] = "changed by caller"
    assert events.snapshot()["messages"][0]["text"] == "original"


@pytest.mark.asyncio
async def test_expired_resolved_confirms_and_cleared_chat_are_not_restored():
    events = hub()
    for key, expiry in [("expired", -1), ("resolved", 60), ("active", 60)]:
        events.publish("confirm.request", {"id": key, "expires_at": time.time() + expiry})
    events.publish("confirm.resolved", {"id": "resolved"})
    events.publish("chat.user", {"text": "discarded"})
    events.publish("chat.cleared")
    await flush()
    snapshot = events.snapshot()
    assert [item["id"] for item in snapshot["confirms"]] == ["active"]
    assert snapshot["messages"] == []
    with pytest.raises(RuntimeError):
        events.seed_history([])
